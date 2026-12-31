"""Verify one saved primary receipt against ABI and its exact canonical block.

Three read-only RPC calls, no retries, scanning, transactions or services.
Dependencies: eth-abi, eth-utils, eth-hash[pycryptodome].
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import time
import urllib.request

from eth_abi import decode, encode
from eth_utils import keccak

RPC = 'https://polygon-bor-rpc.publicnode.com'
CONTRACT = '0xee3afe347d5c74317041e2618c49534daf887c24'
TX = '0x9e7158aa11dc4c722d91acbc3b8b95e342b0cbfeb8265f9a44ce211e62cac0d1'
SIGNATURE = 'DisputePrice(address,address,address,bytes32,uint256,bytes,int256)'
TOPIC = '0x' + keccak(text=SIGNATURE).hex()
ABI_SHA = 'd6a09bb47ed210dcb28635f3e4ddb652dcc106355876c72adb760d4f606a4328'
TYPES = ['bytes32', 'uint256', 'bytes', 'int256']


def check_interface(source):
    if hashlib.sha256(source).hexdigest() != ABI_SHA:
        raise ValueError('interface_sha_mismatch')
    event = re.search(r'event DisputePrice\((.*?)\);', source.decode(), re.S)
    expected = ['address indexed requester', 'address indexed proposer',
                'address indexed disputer', 'bytes32 identifier', 'uint256 timestamp',
                'bytes ancillaryData', 'int256 proposedPrice']
    if not event or [' '.join(x.split()) for x in event[1].split(',')] != expected:
        raise ValueError('interface_layout_mismatch')


def decode_event(log):
    if log.get('removed') is not False or log['address'].lower() != CONTRACT:
        raise ValueError('wrong_contract_or_removed')
    topics = log['topics']
    if len(topics) != 4 or topics[0].lower() != TOPIC:
        raise ValueError('wrong_event_topics')
    addresses = []
    for topic in topics[1:]:
        raw = bytes.fromhex(topic.removeprefix('0x'))
        if len(raw) != 32 or any(raw[:12]):
            raise ValueError('invalid_indexed_address')
        addresses.append('0x' + raw[12:].hex())
    data = bytes.fromhex(log['data'].removeprefix('0x'))
    identifier, timestamp, ancillary, price = decode(TYPES, data, strict=True)
    if encode(TYPES, (identifier, timestamp, ancillary, price)) != data:
        raise ValueError('noncanonical_abi_payload')
    return dict(zip(('requester', 'proposer', 'disputer'), addresses),
                identifier_hex='0x' + identifier.hex(), timestamp=timestamp,
                ancillary_hex='0x' + ancillary.hex(), proposed_price=price,
                ancillary_sha256=hashlib.sha256(ancillary).hexdigest())


def receipt_event(receipt):
    if receipt['transactionHash'].lower() != TX or receipt['status'] != '0x1':
        raise ValueError('wrong_or_failed_receipt')
    matches = [x for x in receipt['logs'] if x['address'].lower() == CONTRACT
               and x.get('topics') and x['topics'][0].lower() == TOPIC]
    if len(matches) != 1:
        raise ValueError('expected_one_dispute')
    log = matches[0]
    for field in ('transactionHash', 'blockHash', 'blockNumber', 'transactionIndex'):
        if log[field] != receipt[field]:
            raise ValueError('receipt_log_identity_mismatch')
    return log, decode_event(log)


def compare_canonical_block(receipt, block):
    if block['hash'] != receipt['blockHash'] or block['number'] != receipt['blockNumber']:
        raise ValueError('canonical_block_mismatch')
    tx_index = int(receipt['transactionIndex'], 16)
    if block['transactions'][tx_index].lower() != TX:
        raise ValueError('block_transaction_mismatch')


def compare_chain(receipt, log, block, logs):
    compare_canonical_block(receipt, block)
    matching = [x for x in logs if x['transactionHash'].lower() == TX
                and x['logIndex'] == log['logIndex']]
    if len(matching) != 1:
        raise ValueError('block_query_missing_or_duplicate_event')
    for field in ('address', 'topics', 'data', 'blockHash', 'blockNumber',
                  'transactionHash', 'transactionIndex', 'logIndex', 'removed'):
        if matching[0][field] != log[field]:
            raise ValueError('block_query_event_mismatch')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--receipt', type=Path, required=True)
    p.add_argument('--interface', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True)
    args = p.parse_args()
    raw_receipt = args.receipt.read_bytes()
    receipt = json.loads(raw_receipt)['result']
    check_interface(args.interface.read_bytes())
    log, decoded = receipt_event(receipt)
    out = dict(version='uma-positive-control.1', started_ms=time.time_ns() // 1000000,
               receipt_sha256=hashlib.sha256(raw_receipt).hexdigest(), abi_sha256=ABI_SHA,
               transaction=TX, rpc=RPC, maximum_rpc_calls=3, calls=[],
               history_complete=False, transactions_sent=0, decoding_verified=False)

    def rpc(method, params):
        if len(out['calls']) >= 3:
            raise ValueError('call_budget_exceeded')
        call = dict(method=method, params=params, sent_ms=time.time_ns() // 1000000)
        out['calls'].append(call)
        request = urllib.request.Request(RPC, data=json.dumps(dict(
            jsonrpc='2.0', id=len(out['calls']), method=method, params=params)).encode(),
            headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(request, timeout=12) as response:
            data = response.read(2 * 1024 * 1024 + 1)
        call['received_ms'] = time.time_ns() // 1000000
        if len(data) > 2 * 1024 * 1024:
            raise ValueError('response_size_cap')
        value = json.loads(data)
        call.update(response_sha256=hashlib.sha256(data).hexdigest(), response=value)
        if 'error' in value or value.get('result') is None:
            raise ValueError('rpc_error_or_null')
        return value['result']

    try:
        if int(rpc('eth_chainId', []), 16) != 137:
            raise ValueError('wrong_chain')
        block = rpc('eth_getBlockByNumber', [receipt['blockNumber'], False])
        compare_canonical_block(receipt, block)
        out.update(receipt_verified=True, decoding_verified=True, decoded=decoded,
                   block_number=int(receipt['blockNumber'], 16),
                   log_index=int(log['logIndex'], 16),
                   block_timestamp=int(block['timestamp'], 16))
        logs = rpc('eth_getLogs', [dict(address=CONTRACT, fromBlock=receipt['blockNumber'],
                                       toBlock=receipt['blockNumber'], topics=[TOPIC])])
        compare_chain(receipt, log, block, logs)
        out.update(status='positive_control_pass', decoding_verified=True,
                   block_number=int(receipt['blockNumber'], 16),
                   log_index=int(log['logIndex'], 16), decoded=decoded,
                   block_timestamp=int(block['timestamp'], 16))
    except Exception as exc:
        out.update(status=('positive_receipt_pass_log_query_failed' if out.get('receipt_verified')
                           else 'positive_control_failed'), error_type=type(exc).__name__,
                   error=str(exc)[:200])
    out['finished_ms'] = time.time_ns() // 1000000
    args.out.write_text(json.dumps(out, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({k: out[k] for k in ('status', 'decoding_verified', 'history_complete')}))
    return 0 if out['decoding_verified'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
