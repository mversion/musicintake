import sys

CLI_COMMANDS = {"preview", "process", "watch"}


def run() -> int:
    args = sys.argv[1:]
    if args and args[0] == "serve":
        from .server import main as serve

        return serve()
    if args and args[0] in CLI_COMMANDS:
        from .cli import main

        return main(args)
    from .gui.app import main

    return main(background="--background" in args, updated="--updated" in args)


if __name__ == "__main__":
    sys.exit(run())
