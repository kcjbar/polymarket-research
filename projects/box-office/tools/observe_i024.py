"""Run one bounded I024 observation cycle in a dedicated workspace."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from boxoffice_bounded_transport import ProcessBoundedTransport
from boxoffice_candidate_handler import BoxOfficeCandidateHandler
from boxoffice_collector_adapter import adapter_class, initialize_workspace


class ObservationJournal(BoxOfficeCandidateHandler):
    PURPOSE = 'I024_observation_only'

    def assess(self, candidate, decision_ms):
        assessment = super().assess(candidate, decision_ms)
        if assessment['state'] == 'READY_PAPER':
            assessment.update(state='OBSERVED', reasons=['entries_disabled_in_observation'])
        return assessment


def observe_once(workspace, *, transport=None, clock=None, quantity=None, evidence_provider=None):
    workspace = Path(workspace).resolve()
    marker = json.loads((workspace/'ISOLATED.json').read_text(encoding='utf8'))
    if marker.get('mode') != ObservationJournal.PURPOSE:
        raise ValueError('observation_workspace_required')
    lock_path = workspace/'observer-lock.db'
    if lock_path.is_symlink():
        raise ValueError('external_lock_forbidden')
    with closing(sqlite3.connect(lock_path, timeout=0)) as lock:
        lock.execute('BEGIN IMMEDIATE')
        observer = adapter_class(journal_class=ObservationJournal)(
            workspace, transport=transport if transport is not None else ProcessBoundedTransport(),
            clock=clock, capital=None if (workspace/'candidate-paper.db').exists() else '1',
            quantity=quantity, evidence_provider=evidence_provider)
        try:
            return observer.cycle()
        finally:
            observer.close()


def initialize_observer(workspace):
    workspace = initialize_workspace(workspace)
    marker = workspace/'ISOLATED.json'
    data = json.loads(marker.read_text(encoding='utf8'))
    marker.write_text(json.dumps(dict(data, mode=ObservationJournal.PURPOSE)), encoding='utf8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace', type=Path)
    parser.add_argument('--init', action='store_true', help='initialize workspace and exit')
    args = parser.parse_args()
    if args.init:
        initialize_observer(args.workspace)
    else:
        print(json.dumps(observe_once(args.workspace), ensure_ascii=False))
