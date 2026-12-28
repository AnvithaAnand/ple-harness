"""Run inside the task via the bridge. Only stage files named in the brief."""
import json
import re
import shutil
from pathlib import Path


def template_map(root, brief):
    def key(name):
        stem = re.sub(r'(?i)(?:^template[\s_.-]*|[\s_.-]*template$)', '', Path(name).stem)
        return re.sub(r'[\s_.-]+', '', stem.casefold())

    outputs = set(re.findall(r'(?i)(?<![\w/.-])([\w.-]+\.xlsx)\b', brief))
    # A quoted templates/foo.xlsx is an input, not another output.
    sources = {}
    for folder in (root/'templates', root/'project'/'templates'):
        for item in sorted(folder.glob('*')):
            if (item.suffix.lower() == '.xlsx' and item.is_file() and
                    not item.is_symlink() and item.resolve().is_relative_to(root)):
                sources.setdefault(key(item.name), []).append(item)
    found, warnings = {}, []
    for stem, items in sources.items():
        matches = [n for n in outputs if key(n) == stem]
        literal = [n for n in matches if 'template' not in n.lower()]
        matches = literal or matches
        if len(items) == len(matches) == 1:
            found[matches[0]] = items[0]
        else:
            warnings.append('Ambiguous template or output: '+', '.join(i.name for i in items))
    return found, warnings


def issued_headers(path):
    import openpyxl
    book = openpyxl.load_workbook(path, read_only=True)
    try:
        result = {}
        for sheet in book:
            row = list(next(sheet.values, ()))
            while row and row[-1] is None:
                row.pop()
            result[sheet.title] = row
        return result
    finally:
        book.close()


def resolve_task(destination, workdir):
    workspace = Path(workdir).resolve(strict=True)
    archive = Path(destination).resolve()
    if not archive.is_relative_to(workspace):
        raise ValueError('Archive outside workdir')
    root = next((p for p in archive.parents if p.is_relative_to(workspace)
                 and (p/'task.md').is_file() and not (p/'task.md').is_symlink()), None)
    if root is None:
        return {}
    brief = (root/'task.md').read_text()
    templates, warnings = template_map(root, brief)
    staged = {}
    for name, source in templates.items():
        folder = root/'.ple-work'
        if folder.is_symlink():
            raise ValueError('Invalid working directory')
        folder.mkdir(exist_ok=True)
        dest = folder/name
        if dest.is_symlink() or dest.exists():
            warnings.append('Existing work left untouched: '+name)
            continue
        shutil.copyfile(source, dest)
        staged[name] = list(issued_headers(source))
    return dict(workspace=str(workspace), root=str(root), archive=str(archive), workbooks=staged, warnings=warnings)
