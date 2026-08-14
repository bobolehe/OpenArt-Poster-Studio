import sys

from poster_hub.cli import main


if __name__ == "__main__":
    if len(sys.argv) == 1:
        sys.argv.append("import")
    main()
