import multiprocessing
import sys

from photopack.cli import main

if __name__ == "__main__":
    multiprocessing.freeze_support()  # нужно для сборки в .exe
    sys.exit(main())
