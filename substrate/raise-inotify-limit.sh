#!/usr/bin/env bash
set -euo pipefail
# Run as an administrator. This changes a host-wide kernel limit until reboot.
sysctl -w fs.inotify.max_user_instances=1024
