"""PyInstaller hook for Janome mmap system dictionary files."""

from __future__ import annotations

from PyInstaller.utils.hooks import collect_data_files

# Janome reads entries_compact*.py via mmap directly rather than Python import.
datas = collect_data_files("janome", include_py_files=True)
