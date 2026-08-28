import argparse
import sys

from . import config


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="openwisper", description=__doc__)
    parser.add_argument("--list-devices", action="store_true",
                        help="print audio input devices and exit")
    parser.add_argument("--config", action="store_true",
                        help="print the config file path and exit")
    parser.add_argument("--once", action="store_true",
                        help="one dictation, no tray, print raw and polished text")
    parser.add_argument("--no-polish", action="store_true",
                        help="paste the raw transcript, skipping the Claude cleanup")
    parser.add_argument("--headless", action="store_true",
                        help="no tray or pill; status goes to stdout")
    args = parser.parse_args(argv)

    if args.list_devices:
        from .audio import list_devices

        print(list_devices())
        return 0

    cfg = config.load()
    if args.config:
        print(config.config_path())
        return 0
    if args.no_polish:
        cfg["polish"]["enabled"] = False

    from .app import App

    App(cfg, once=args.once, headless=args.headless).start()
    return 0


if __name__ == "__main__":
    sys.exit(main())
