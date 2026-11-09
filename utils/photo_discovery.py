"""Bounded subprocess entry point for discovering photos on network folders."""
import json
import os
import sys

SUPPORTED = ('.jpg', '.jpeg', '.png', '.bmp', '.gif', '.webp')

def discover(folders):
    paths = []
    for folder in folders:
        if not os.path.isdir(folder):
            continue
        for root, _, files in os.walk(folder):
            for name in sorted(files):
                if name.lower().endswith(SUPPORTED):
                    paths.append(os.path.join(root, name))
    return paths

if __name__ == '__main__':
    try:
        print(json.dumps(discover(sys.argv[1:])), flush=True)
    except (OSError, RuntimeError):
        print('[]', flush=True)
