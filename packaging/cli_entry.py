"""Точка входа photopack-cli.exe (консольная версия)."""
import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from photopack.cli import main
    sys.exit(main())
