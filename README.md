# Polymarket Research

Research code and tested market hypotheses. Each project page describes the result, the evidence used, and the limits of the check. Paper results and historical calculations apply to the scenarios tested.

| Project | Evidence |
| --- | --- |
| [I024: Weekend box office](projects/box-office/README.md) | Paper trading |
| [I040.9.14: Buying NO](projects/buy-no/README.md) | Paper components |
| [I004.1: YES and NO arbitrage](projects/binary-complement/README.md) | Paper scenarios |
| [I004.1.2: NegRisk baskets](projects/neg-risk/README.md) | Paper scenarios |
| [Basket execution simulator](projects/paper-execution/README.md) | Component tests |
| [I004.3.1: Earnings markets (B6 prime)](projects/earnings-b6/README.md) | Historical review |
| [I015.1: Pairs on market ladders](projects/ladder-pairs/README.md) | Conditional calculation |
| [I006: Threshold baskets (Z2)](projects/threshold-baskets/README.md) | Payout verification |
| [I026: NO under strict rules](projects/strict-no/README.md) | Historical review |
| [I040.9.10: Polymarket and Kalshi](projects/cross-venue/README.md) | Candidate rejected |
| [I040.9.6: Sports line and schedule checks](projects/sports-hedge/README.md) | Candidate rejected |
| [I010: After market close](projects/after-end/README.md) | Historical review |
| [I007.2: Passive sale of dated YES contracts](projects/passive-yes/README.md) | Execution review |
| [I004.4: Passive entry on favorites](projects/passive-favorite/README.md) | Execution review |
| [Polybot equal-share pairs](projects/equal-share-pairs/README.md) | Planner tests |
| [I036: UMA dispute events](projects/uma-disputes/README.md) | Positive control |
| [I038: AAA gasoline prices](projects/gas-prices-aaa/README.md) | Timing verification |
| [I023: Election results and publication timing](projects/elections/README.md) | Source verification |
| [I004.9: Mentions in broadcasts](projects/mentions/README.md) | Paper loss |
| [Rotten Tomatoes rating changes](projects/rotten-tomatoes/README.md) | Source verification |
| [App Store chart leader](projects/app-store/README.md) | Source verification |
| [Billboard Hot 100 leader](projects/billboard/README.md) | Source verification |
| [Bands: Queue and cancellation](projects/bands/README.md) | Component review |
| [OpenThomas and Polymarket Agents](projects/forecast-agents/README.md) | Component review |

Run the bundled tests with Python 3.12. From a project directory with tests, run `python -B -m unittest discover -s tests`. The AAA project requires `tzdata` on Windows. Some historical scripts require additional inputs or earlier tools to reproduce their results. See [local validation](VALIDATION.md).

Trading databases, private archives, and server configuration are stored separately. `SOURCE_HASHES.json` records upstream file hashes before publication edits.

## Privacy

Keep third-party account identifiers, participant profiles, raw receipts, and transaction-level captures in private research storage. Publish aggregate results or synthetic fixtures. Public contract addresses and market identifiers may be included when needed to reproduce a check.
