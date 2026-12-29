"""Build a clean, auditable GitHub release snapshot from an explicit allowlist."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import subprocess
from urllib.parse import unquote
import zipfile

ROOT = Path(__file__).resolve().parents[1]
LIST = 'tools/release-files.txt'
NAME = 'faceship-mgpu'

TOP_REQUIRED = {
    '.gitattributes', '.gitignore', 'LICENSE', 'PLAY.cmd',
    'README.md', 'README_CN.md', 'RELEASE_NOTES.md', 'START-HERE.md', 'THIRD_PARTY.md',
}
TOP_DOCS_STRICT_LINKS = {'README.md', 'README_CN.md', 'START-HERE.md', 'RELEASE_NOTES.md', 'THIRD_PARTY.md'}
ALLOWED_SUFFIXES = {'.py', '.rs', '.wgsl', '.cs', '.cmd', '.md', '.svg', '.csv', '.json', '.toml', '.lock'}
SENSITIVE = re.compile(
    r'-----BEGIN [A-Z ]*PRIVATE KEY-----|github_pat_[\w]{20,}|gh[pousr]_[\w]{20,}|'
    r'sk-(?:proj-)?[\w-]{25,}|AKIA[A-Z0-9]{16}|https?://[^/\s]+@|'
    r'[A-Z]:[\\/]+Users[\\/]+|/(?:home|Users)/[\w.-]+/|'
    r'(?:password|api[_-]?key|access[_-]?token)\s*[:=]\s*["\x27][^\s"\x27]{8,}',
    re.I,
)


def allowed(name: str) -> bool:
    if name in TOP_REQUIRED or name in (LIST, 'tools/release.py', 'tools/build.py',
                                        'tools/pt-smoke/.gitignore', 'tools/vk-transfer/.gitignore'):
        return True
    if '/' not in name:
        return False
    if not re.fullmatch(r'[\w.-]+(?:/[\w.-]+)+', name):
        return False
    parts = name.split('/')
    if any(p.startswith('.') or p.endswith('.') for p in parts):
        return False
    if 'target' in parts or '__pycache__' in parts:
        return False
    # Reports: publish only clean numerical datasets & timeline SVG under reports/data/
    if parts[0] == 'reports':
        return len(parts) == 3 and parts[1] == 'data' and PurePosixPath(name).suffix.lower() in {'.csv', '.svg', '.json'}
    if parts[0] == 'tests':
        return PurePosixPath(name).suffix.lower() in ALLOWED_SUFFIXES
    if parts[0] == 'tools':
        suffix = PurePosixPath(name).suffix.lower()
        # Exclude internal milestone process notes under tools/p* and tools/baseline/*.md
        if suffix == '.md' and parts[1] not in ('vk-transfer', 'pt-smoke', 'validation'):
            return False
        return suffix in ALLOWED_SUFFIXES
    return False


def read_file(root: Path, name: str) -> bytes:
    if not allowed(name):
        raise ValueError(f'Unapproved path: {name}')
    path = root / name
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > 2**21:
        raise ValueError(f'Unexpected file or size > 2 MiB: {name}')
    data = path.read_bytes()
    text = data.decode('utf-8')
    if '\0' in text or SENSITIVE.search(text):
        raise ValueError(f'Binary data or private information found in {name}')
    if name.endswith('.json'):
        json.loads(text)
    if name.endswith('.svg') and re.search(r'<(?:script|image)\b|data:|(?:xlink:)?href=', text, re.I):
        raise ValueError(f'Review SVG contents: {name}')
    data = data.replace(b'\r\n', b'\n')
    return data.replace(b'\n', b'\r\n') if name.endswith('.cmd') else data


def collect(root: Path) -> dict[str, bytes]:
    names = read_file(root, LIST).decode('utf-8').splitlines()
    if names != sorted(set(names)) or len({n.casefold() for n in names}) != len(names):
        raise ValueError('Release list must be sorted and case-insensitively unique')
    if not TOP_REQUIRED.union({LIST, 'tools/release.py'}).issubset(names):
        raise ValueError('Incomplete release list (missing required top-level files)')
    files = {name: read_file(root, name) for name in names}
    for name in TOP_DOCS_STRICT_LINKS:
        data = files[name].decode('utf-8')
        for link in re.findall(r'\]\(([^)]+)\)', data):
            if link.startswith(('https://', 'http://', '#')):
                continue
            target = posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(link.split('#')[0])))
            if target not in files and not any(p.startswith(target + '/') for p in files):
                raise ValueError(f'Broken local link in {name}: {link}')
    return files


def git(repo: Path, *args: str) -> bytes:
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT='0')
    return subprocess.check_output(['git', '-c', 'core.autocrlf=false', *args], cwd=repo, env=env)


def snapshot(out: Path, files: dict[str, bytes], *, author_name: str, author_email: str) -> None:
    out.mkdir(parents=True, exist_ok=False)
    repo = out / NAME
    repo.mkdir()
    git(repo, 'init', '-q', '--template=', '-b', 'main')
    if not (repo / '.git').is_dir() or Path(git(repo, 'rev-parse', '--show-toplevel').decode().strip()) != repo:
        raise ValueError('Expected an independent repository')
    hashes = {}
    for name, data in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        hashes[name] = hashlib.sha256(data).hexdigest()
    git(repo, 'add', '--', *files)
    git(
        repo,
        '-c', f'user.name={author_name}',
        '-c', f'user.email={author_email}',
        'commit', '-qm', 'Add FaceShip-mGPU Vulkan dual-GPU path tracing patches, tools, and reports',
    )
    commit = git(repo, 'rev-parse', 'HEAD').decode().strip()
    if (
        git(repo, 'remote')
        or git(repo, 'status', '--porcelain')
        or git(repo, 'rev-list', '--all', '--count').strip() != b'1'
        or set(git(repo, 'ls-tree', '-rz', '--name-only', 'HEAD').decode().split('\0')[:-1]) != set(files)
    ):
        raise ValueError('Unexpected Git snapshot contents')
    git(repo, 'fsck', '--full')
    bundle = out / (NAME + '.bundle')
    git(repo, 'bundle', 'create', str(bundle), 'refs/heads/main', 'HEAD')
    git(repo, 'bundle', 'verify', str(bundle))
    archive = out / (NAME + '-source.zip')
    with zipfile.ZipFile(archive, 'x', compression=zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(NAME + '/' + name, data)
    with zipfile.ZipFile(archive) as z:
        if len(z.namelist()) != len(files) or any(z.read(NAME + '/' + n) != b for n, b in files.items()):
            raise ValueError('ZIP mismatch')
    manifest = out / 'manifest.json'
    manifest.write_text(
        json.dumps({'branch': 'main', 'commit': commit, 'files_sha256': hashes}, indent=2, ensure_ascii=False) + '\n',
        encoding='utf-8',
        newline='\n',
    )
    (out / 'SHA256SUMS.txt').write_text(
        ''.join(f'{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n' for p in (archive, bundle, manifest)),
        encoding='ascii',
        newline='\n',
    )
    print(commit, out)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--output', help='New directory name under build/')
    parser.add_argument('--author-name', default='FaceShip-mGPU Snapshot')
    parser.add_argument('--author-email', default='snapshot@example.invalid')
    args = parser.parse_args(argv)
    files = collect(ROOT)
    print(f'Checked {len(files)} source files')
    if args.output is not None:
        out = ROOT / 'build' / args.output
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', args.output) or out.resolve() != out:
            parser.error('Choose a simple new folder name under build/')
        snapshot(out, files, author_name=args.author_name, author_email=args.author_email)


if __name__ == '__main__':
    main()
