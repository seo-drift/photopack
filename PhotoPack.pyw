"""Запуск окна PhotoPack двойным щелчком (без консоли). Он же — точка входа для сборки .exe."""
import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from photopack.gui.app import main
    sys.exit(main())
