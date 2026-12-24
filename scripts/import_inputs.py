"""Copy only the allowlisted participant materials. Never open the answer key."""
import csv
import hashlib
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
source = Path(sys.argv[1]) if len(sys.argv) > 1 else root.parent / 'benchmark/batch1-v2/offline'
with (root / 'dataset/files.tsv').open(encoding='utf8') as f:
    rows = list(csv.DictReader(f, delimiter='\t'))
for row in rows:
    name = row['文件']
    if Path(name).is_absolute() or '..' in Path(name).parts:
        raise ValueError(name)
    data = (source / name).read_bytes()
    if hashlib.sha256(data).hexdigest() != row['SHA256']:
        raise ValueError(f'源文件校验失败 {name}')
    dest = root / '.local/inputs' / name
    if dest.exists() and dest.read_bytes() != data:
        raise ValueError(f'拒绝覆盖不同内容 {dest}')
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
print(f'已核对 {len(rows)} 个题面文件')
