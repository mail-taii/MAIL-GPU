"""Enumerate literal OpenSSH aliases without starting ssh or evaluating Match exec."""

from pathlib import Path
import re
import shlex

CONFIG = Path.home() / ".ssh" / "config"
ALIAS = re.compile(r"[\w][\w.-]{0,127}")


def discover(path=None):
    config = Path(path or CONFIG)
    aliases, seen, notes = {}, set(), set()

    def read(source, root, depth):
        if depth > 12 or len(seen) >= 128:
            notes.add("已达到 Include 读取上限")
            return
        source = source.resolve()
        if not source.is_relative_to(root):
            notes.add("已跳过 .ssh 目录外的配置文件")
            return
        if source in seen:
            return
        seen.add(source)
        if not source.is_file() or source.stat().st_size > 2**20:
            notes.add("配置文件不存在或超过 1 MiB")
            return
        # Only Host and Include directives, never return key paths, passwords or commands.
        for line in source.read_text(encoding="utf-8-sig").splitlines():
            m = re.match(r"^\s*(Host|Include)(?:\s*=\s*|\s+)(.+)$", line, re.I)
            if not m:
                continue
            try:
                words = shlex.split(m[2], comments=True)
            except ValueError:
                notes.add("配置中有无法解析的行")
                continue
            if m[1].lower() == "host":
                for name in words:
                    if ALIAS.fullmatch(name):
                        aliases.setdefault(name.casefold(), name)
                continue
            for expr in words:
                if expr.startswith("~/.ssh/"):
                    expr = expr[7:]
                pattern = Path(expr)
                if pattern.is_absolute():
                    if not pattern.is_relative_to(root):
                        notes.add("已跳过 .ssh 目录外的 Include")
                        continue
                    pattern = pattern.relative_to(root)
                if ".." in pattern.parts or "**" in expr or pattern.anchor or not pattern.name:
                    notes.add("已跳过不支持的 Include 路径")
                    continue
                for child in sorted(root.glob(pattern.as_posix())):
                    if len(seen) >= 128:
                        notes.add("已达到 Include 读取上限")
                        break
                    if child.is_file():
                        read(child, root, depth + 1)

    try:
        read(config, config.parent.resolve(), 0)
    except (OSError, RuntimeError, ValueError):
        notes.add("无法完整读取 ~/.ssh/config，请检查权限、路径及 UTF-8 编码")
    return list(aliases.values()), "。".join(sorted(notes))
