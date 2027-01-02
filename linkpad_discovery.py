"""Short, unprivileged status probe invoked only while Computer is visible."""
import json
from linkpad_client import LinkPadClient, LinkPadError, _Offline


def status():
    try:
        state, name = LinkPadClient().discover()
        return state, name, ""
    except _Offline:
        return "offline", "", "请检查 WireGuard 和电脑上的 LinkPad"
    except LinkPadError as exc:
        return "error", "", str(exc)
    except Exception:
        return "error", "", "找不到电脑，请重试"


if __name__ == "__main__":
    print(json.dumps(status()))
