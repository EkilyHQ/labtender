import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from .client import Endpoint, JobError
from .files import allowed_root


def connection_path():
    return Path.home() / ".local/share/labtender-mcp/connection.json"


def save_connection(api: Endpoint, mode, roots):
    # The connection is local to this user, outside the plugin cache.
    target = connection_path()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    config = {"url": api.url, "mode": mode, "roots": [str(p) for p in roots]}
    with NamedTemporaryFile("w", dir=target.parent, encoding="utf-8", delete=False) as f:
        json.dump(config, f, ensure_ascii=False)
    try:
        os.replace(f.name, target)
    finally:
        Path(f.name).unlink(missing_ok=True)


def read_connection():
    try:
        path = connection_path()
        stat = path.lstat()
        if (
            path.is_symlink()
            or not path.is_file()
            or stat.st_mode & 0o077
            or stat.st_uid != os.getuid()
            or stat.st_size > 65536
        ):
            raise ValueError
        value = json.loads(path.read_text(encoding="utf-8"))
        if (
            not isinstance(value, dict)
            or set(value) != {"url", "mode", "roots"}
            or not isinstance(value["url"], str)
            or value["mode"] not in ("read", "queue", "print")
            or not isinstance(value["roots"], list)
            or not all(isinstance(root, str) for root in value["roots"])
        ):
            raise ValueError
        roots = [allowed_root(r) for r in value["roots"]]
        if value["roots"] != [str(r) for r in roots]:
            raise ValueError
        return Endpoint(value["url"]), value["mode"], roots
    except (ValueError, OSError):
        raise JobError("请运行 configure_labtender 连接看板") from None


MODES = {"只读": "read", "可排队": "queue", "可开印": "print"}


def current():
    try:
        return read_connection()
    except JobError:
        return None


def connection_key(connection):
    if connection is None:
        return None
    api, mode, roots = connection
    return api.url, mode, tuple(roots)


def form(connection):
    address = {"type": "string", "title": "看板地址", "description": "仅限本机，例如 http://127.0.0.1:8080"}
    mode = {"type": "string", "title": "权限", "enum": list(MODES), "default": "只读"}
    if connection:
        address["default"] = connection[0].url
        mode["default"] = next(k for k, v in MODES.items() if v == connection[1])
    return {
        "type": "object",
        "properties": {"url": address, "permission": mode},
        "required": ["url", "permission"],
    }


def selection(answer):
    if not isinstance(answer, dict) or set(answer) != {"url", "permission"}:
        raise JobError("请填写看板地址并选择权限")
    url, name = answer["url"], answer["permission"]
    if not isinstance(name, str) or name not in MODES or not isinstance(url, str):
        raise JobError("看板地址或权限无效")
    url = url.strip()
    if url.endswith("/#settings"):
        url = url[: -len("#settings")]
    if url.rstrip("/").endswith("/mcp"):
        url = url.rstrip("/")[:-4]
    if "://" not in url:
        url = "http://" + url.rstrip("/") + (":8080" if ":" not in url else "")
    return Endpoint(url), MODES[name]


def plugin_roots(mode):
    if mode == "read":
        return []
    folder = Path.home() / "Labtender"
    if folder.is_symlink():
        raise JobError("~/Labtender 不能是符号链接，请换用普通文件夹")
    folder.mkdir(mode=0o700, exist_ok=True)
    return [allowed_root(str(folder))]
