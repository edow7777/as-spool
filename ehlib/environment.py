"""Owner-initiated workspace snapshots. A restore always creates another workspace."""
from . import workspace
from .notebook import NotebookError, check


def handle(root, state, data):
    try:
        if data == {"action": "environment_status"}:
            return workspace.info(root)
        if data.keys() == {"action", "confirm"} and data["action"] == "environment_backup":
            check(data["confirm"] is True)
            path = workspace.backup(root)
            return {"saved": str(path)}
        check(data.keys() == {"action", "confirm", "id"}
              and data["action"] == "environment_restore" and data["confirm"] is True)
        name = data["id"]
        check(type(name) is str and name in workspace.info(root)["backups"],
              "この作業場所の一覧から控えを選んでください。")
        path = workspace.restore(root, name)
        return {"destination": str(path)}
    except NotebookError:
        raise
    except (OSError, ValueError):
        raise NotebookError("作業場所、空き容量、控えの内容を確認してください。") from None
