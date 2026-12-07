from __future__ import annotations

import argparse
import sys
import time

from assistant.bootstrap import build_runtime, print_banner, run_self_test
from assistant.config import load_settings
from assistant.logging_setup import log_info, log_rule, log_section, log_warn
from assistant.stdin_cmd import StdinCommandMode


def main() -> int:
    parser = argparse.ArgumentParser(description="Teaching Screen Assistant v2")
    parser.add_argument(
        "--mode",
        choices=["hotkeys", "telegram", "hybrid"],
        help="Override CONTROL_MODE for this run",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run capture/batch smoke test then exit",
    )
    parser.add_argument(
        "--check-hotkeys",
        action="store_true",
        help="Interactive tap-to-verify mode for configured hotkeys",
    )
    args = parser.parse_args()

    try:
        settings = load_settings(mode_override=args.mode)
    except Exception as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    mode_note = settings.fallback_reason
    if mode_note:
        log_warn("START", mode_note)

    if args.check_hotkeys:
        from assistant.modes.hotkeys import run_check_hotkeys

        return run_check_hotkeys(settings.hotkeys)

    if args.self_test:
        return run_self_test(settings)

    queue, dispatcher, manager, mode = build_runtime(settings)
    stdin_ok = StdinCommandMode(queue).available
    print_banner(settings, stdin_ok=stdin_ok, mode_note=mode_note)
    dispatcher.start()
    mode.start()

    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        log_section("STOP")
        log_info("STOP", "Stopped by user")
        log_rule()
    finally:
        try:
            mode.stop()
        except Exception:
            pass
        dispatcher.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
