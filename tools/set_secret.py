#!/usr/bin/env python3
# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""
Store one secret in .env without it ever appearing on screen, in the shell history or in a chat.

    python tools/set_secret.py GRAFANA_SA_TOKEN      # then paste the value at the hidden prompt
"""
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from wafercell.config import set_env  # noqa: E402

if len(sys.argv) != 2:
    sys.exit(__doc__)
key = sys.argv[1]
value = getpass.getpass(f'paste {key} (hidden) and press Enter: ').strip()
if not value:
    sys.exit('nothing pasted; .env unchanged')
set_env({key: value})
print(f'{key} saved to .env ({len(value)} characters)')
