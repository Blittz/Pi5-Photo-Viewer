"""Read-only health probes, executed in disposable processes off the GUI thread."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

EXPECTED_PHOTO_MOUNT = Path.home() / 'server' / 'Shared'
BOT_SERVICE = 'discord-bot.service'
# The bot publishes photo-saving health here (same private directory as the scheduled-event feed). Set the same
# BOT_HEALTH_FILE in both applications to move it.
BOT_HEALTH_FILE = Path(os.getenv('BOT_HEALTH_FILE', str(Path.home() / '.local/state/discord-photo-viewer/bot-health.json'))).expanduser()
SAVER_STALE_SECONDS = 180
SAVER_MAX_BYTES = 16 * 1024
# Fixed wording per issue code, in priority order. The file only ever carries codes, so a damaged or hostile file
# cannot put its own text on screen.
SAVER_MESSAGES = {
    'readonly': 'Photo saving blocked: share is read-only',
    'denied': 'Photo saving blocked: no write permission',
    'full': 'Photo saving blocked: share is full',
    'unavailable': 'Photo saving blocked: share unavailable',
    'failing': 'Photo downloads are failing',
    'review': 'Photo folders need review',
    'discord': 'Discord channel checks failing',
    'gateway': 'Discord connection lost',
    'inactive': 'Photo saver is not running',
}
SAVER_UNKNOWN = 'Photo bot reports a problem'
SAVER_STALE = 'Photo bot not responding'
SAVER_UNAVAILABLE = 'Photo bot status unavailable'


def mount_identity(mount):
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        fields = line.split()
        separator = fields.index('-')
        name = fields[4]
        for escaped, char in [('\\040', ' '), ('\\011', '\t'), ('\\012', '\n'), ('\\134', '\\')]:
            name = name.replace(escaped, char)
        if name == str(mount) and fields[separator + 1] == 'cifs':
            major, minor = map(int, fields[2].split(':'))
            return fields[0], os.makedev(major, minor)
    return None


def check_share(mount, folders):
    mount = Path(os.path.abspath(mount))
    identity = mount_identity(mount)
    if identity is None:
        return False, 'Photo share not mounted'
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    root_fd = os.open(mount, flags)
    try:
        if os.fstat(root_fd).st_dev != identity[1]:
            return False, 'Photo share mount changed'
        # A successful listing is enough: an empty folder is healthy. Do not
        # recursively scan photos, read credentials, create probes, or write files.
        with os.scandir(root_fd) as entries:
            next(entries, None)
        for folder in folders:
            path = Path(os.path.abspath(folder))
            try:
                parts = path.relative_to(mount).parts
            except ValueError:
                continue  # Local and other selected folders are unaffected.
            fd = os.dup(root_fd)
            try:
                for part in parts:
                    child = os.open(part, flags, dir_fd=fd)
                    os.close(fd)
                    fd = child
                if os.fstat(fd).st_dev != identity[1]:
                    return False, 'Photo share mount changed'
                with os.scandir(fd) as entries:
                    next(entries, None)
            finally:
                os.close(fd)
        if mount_identity(mount) != identity:
            return False, 'Photo share mount changed'
        return True, ''
    finally:
        os.close(root_fd)


def check_bot():
    result = subprocess.run(
        ['systemctl', '--system', 'show', BOT_SERVICE, '--property=ActiveState', '--value'],
        capture_output=True, text=True, timeout=3, check=False,
        env={**os.environ, 'SYSTEMD_PAGER': '', 'SYSTEMD_COLORS': '0'})
    if result.returncode:
        return False, 'Photo bot service status unavailable'
    if result.stdout.strip() != 'active':
        return False, 'Photo bot service stopped'
    return True, ''


def read_saver_status(path):
    # Never follow symlinks or read special files; bound the size; validate the shape.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise ValueError('Not a regular file')
        data = file.read(SAVER_MAX_BYTES + 1)
    if len(data) > SAVER_MAX_BYTES:
        raise ValueError('Oversized status')
    status = json.loads(data)
    if not isinstance(status, dict) or status.get('schema_version') != 1:
        raise ValueError('Unsupported status')
    issues = status.get('issues')
    if not isinstance(issues, list) or not all(isinstance(code, str) for code in issues) or len(issues) > 32:
        raise ValueError('Invalid issues')
    updated = datetime.fromisoformat(status['updated_at'])
    if updated.tzinfo is None:
        raise ValueError('Missing timezone')
    return updated.astimezone(timezone.utc), issues


def check_saver(path, now=None):
    """Healthy only when the bot wrote the file recently and reports no photo-saving problem."""
    updated, issues = read_saver_status(path)
    age = ((now or datetime.now(timezone.utc)) - updated).total_seconds()
    if age > SAVER_STALE_SECONDS or age < -300:
        return False, SAVER_STALE
    messages = [SAVER_MESSAGES[code] for code in SAVER_MESSAGES if code in issues]
    if any(code not in SAVER_MESSAGES for code in issues):
        messages.append(SAVER_UNKNOWN)
    if not messages:
        return True, ''
    # Keep the on-screen warning short: two messages, then a count.
    shown = ' · '.join(messages[:2])
    return False, shown + (f' · +{len(messages) - 2} more' if len(messages) > 2 else '')


def main():
    kind = sys.argv[1]
    try:
        if kind == 'share':
            result = check_share(sys.argv[2], sys.argv[3:])
        elif kind == 'bot':
            result = check_bot()
        elif kind == 'saver':
            result = check_saver(sys.argv[2])
        else:
            raise ValueError('Unknown check')
    except Exception:
        result = (False, 'Photo share unreadable' if kind == 'share'
                  else SAVER_UNAVAILABLE if kind == 'saver'
                  else 'Photo bot service status unavailable')
    print(json.dumps({'ok': result[0], 'message': result[1]}))


if __name__ == '__main__':
    main()
