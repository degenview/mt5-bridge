#!/usr/bin/env python3
"""Writes the exe's version resource for PyInstaller's --version-file:

    python python/version_info.py version.txt

Windows shows its description as the program's name in Task Manager and in the file's
Properties, and the version there, so both come from the bridge itself.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import degenview_mt5 as core  # noqa: E402

NAME = "DegenView MT5 Bridge"


def resource(version: str) -> str:
    numbers = tuple((list(int(part) for part in version.split("-")[0].split(".")) + [0] * 4)[:4])
    strings = {
        "CompanyName": "DegenView",
        "FileDescription": NAME,
        "FileVersion": version,
        "InternalName": "DegenViewMT5Bridge",
        "OriginalFilename": "DegenViewMT5Bridge.exe",
        "ProductName": NAME,
        "ProductVersion": version,
    }
    table = ",\n          ".join(f"StringStruct({key!r}, {value!r})" for key, value in strings.items())
    return f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
          {table}])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""


if __name__ == "__main__":
    with open(sys.argv[1], "w", encoding="utf-8") as handle:
        handle.write(resource(core.__version__))
