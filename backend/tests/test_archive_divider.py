"""The deploy step upgrades old generated styles without rebuilding live products."""

import subprocess
from pathlib import Path


def test_archive_divider_upgrade(tmp_path):
    repo = Path(__file__).resolve().parents[2]
    rule = ".archive li { padding: 1.35rem 0; border-bottom: 1px solid var(--rule); }"
    css = tmp_path / "example" / "site" / "site.css"
    css.parent.mkdir(parents=True)
    template = (repo / "site-template/site.css.j2").read_text()
    archive = "\n".join(line for line in template.splitlines() if line.startswith(".archive li"))
    assert ":not(:last-child)" in archive
    css.write_text(f"/* theme */\n{rule}\n")
    custom = tmp_path / "custom" / "site" / "site.css"
    custom.parent.mkdir(parents=True)
    custom.write_text("/* custom */\n")
    command = ["bash", repo / "infra/deploy/update-archive-divider.sh", tmp_path]
    subprocess.run(command, check=True)
    assert css.read_text() == f"/* theme */\n{archive}\n"
    inode = css.stat().st_ino
    subprocess.run(command, check=True)
    assert css.stat().st_ino == inode
    assert custom.read_text() == "/* custom */\n"
