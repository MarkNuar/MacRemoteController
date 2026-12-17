#!/bin/bash
# Double-click in Finder to run the sender in a Terminal window. Ctrl+C or close the window to stop.
cd "$(dirname "$0")/.." || exit 1
python3 sender/sender.py "$@"
echo
read -r -p "Sender stopped. Press Enter to close."
