import argparse

from .client import Dashboard, JobError
from .connection import save_connection
from .files import allowed_root
from .server import Service
from .stdio import run


def main():
    parser = argparse.ArgumentParser(prog="labtender-mcp", description="Labtender 本地 stdio MCP 服务")
    parser.add_argument("--url", help="可信局域网看板地址，含端口")
    parser.add_argument(
        "--mode", choices=["read", "queue", "print"], help="只读、可预检与排队、可确认开印。默认只读"
    )
    parser.add_argument(
        "--root", action="append", default=[], help="允许上传的专用目录，可多次指定。默认禁止读取本地文件"
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--save-for-plugin", action="store_true", help="保存此电脑上的插件连接设置并退出")
    action.add_argument("--plugin", action="store_true", help="使用已保存的插件连接设置")
    args = parser.parse_args()
    try:
        if args.plugin:
            if args.url is not None or args.mode or args.root:
                parser.error("--plugin 不接受其他连接参数")
            run(Service(plugin=True))
            return
        else:
            if not args.url:
                parser.error("请提供 --url")
            api = Dashboard(args.url)
            mode = args.mode or "read"
            roots = [allowed_root(folder) for folder in args.root]
            if args.save_for_plugin:
                save_connection(api, mode, roots)
                print(f"已保存 Labtender 连接 · {api.url} · {mode}")
                return
    except (JobError, OSError) as exc:
        parser.error(str(exc))
    run(Service((api, mode, roots)))


if __name__ == "__main__":
    main()
