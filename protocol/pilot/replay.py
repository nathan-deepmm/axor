"""Read one C1 trace from stdin, print an array of post-action snapshots.

Example (from protocol/pilot):
python3 replay.py <<'JSON'
{"config":{"start":10000,"step":400,"rounds":2,"fee":7,"shortBps":2500,"eventMax":5},
 "actions":[["place",100,"alice",true,500,3,500],["place",100,"bob",false,0,3,200],
            ["mark",10000,1,100],["advance",10001,1,"relay"],["stop",10002,"bob"],
            ["mark",10400,2,98],["advance",10400,2,"relay"],["report",10400,2],
            ["resolve",10401],["collect",10402,"alice"],["withdraw",10403,"alice"]]}
JSON

Invalid traces fail the whole replay (nonzero exit, diagnostic on stderr).
JSON integers are exact; consumers should use a lossless parser for wide inputs.
"""

import json
import sys

from model import Market, require


ACTIONS = {
    "place": Market.place,
    "stop": Market.stop,
    "mark": Market.mark,
    "advance": Market.advance,
    "report": Market.report,
    "resolve": Market.resolve,
    "collect": Market.collect,
    "withdraw": Market.withdraw,
}


def replay(trace):
    if type(trace) is not dict or trace.keys() != {"config", "actions"}:
        raise ValueError("expected config and actions")
    config, actions = trace["config"], trace["actions"]
    if type(config) is not dict or type(actions) is not list:
        raise ValueError("invalid trace")
    try:
        market = Market(**config)
    except TypeError as exc:
        raise ValueError(f"config: {exc}") from exc
    snapshots = []
    for index, action in enumerate(actions):
        try:
            if type(action) is not list or not action or type(action[0]) is not str:
                raise ValueError("invalid action")
            require(action[0] in ACTIONS, "unknown action")
            ACTIONS[action[0]](market, *action[1:])
        except (TypeError, ValueError) as exc:
            raise ValueError(f"actions[{index}]: {exc}") from exc
        snapshots.append(market.snapshot())
    return snapshots


def _unique_object(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate JSON key")
    return result


def _reject_number(token):
    raise ValueError(f"expected an integer, got {token}")


if __name__ == "__main__":
    try:
        document = json.load(sys.stdin, object_pairs_hook=_unique_object,
                             parse_float=_reject_number, parse_constant=_reject_number)
        print(json.dumps(replay(document), sort_keys=True, separators=(",", ":")))
    except ValueError as error:
        sys.exit(f"replay: {error}")
