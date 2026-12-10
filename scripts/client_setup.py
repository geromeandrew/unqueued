import argparse
from pathlib import Path

from app.client_setup import ClientSetup


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Manage the installation's active Client setup.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("show", help="Print the current setup as JSON")
    for command in ("validate", "publish"):
        subcommand = commands.add_parser(command)
        subcommand.add_argument("path", type=Path)
    args = parser.parse_args(argv)
    if args.command == "show":
        from app import db

        setup = db.get_client_setup()
        if setup is None:
            parser.error("No Client setup is published")
        print(setup.model_dump_json(indent=2))
        return
    try:
        setup = ClientSetup.model_validate_json(args.path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if args.command == "publish":
        from app import db

        db.publish_client_setup(setup)
    print(f"{'Published' if args.command == 'publish' else 'Validated'} setup for {setup.business_name}")


if __name__ == "__main__":
    main()
