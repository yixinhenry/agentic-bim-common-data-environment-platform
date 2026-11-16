# GNU LibreDWG 0.14

This directory contains an unmodified Win64 runtime from the official GNU
LibreDWG 0.14 release. The application invokes `dwgread.exe` as a separate
process to convert uploaded DWG files to DXF.

- Upstream: https://www.gnu.org/software/libredwg/
- Release: https://github.com/LibreDWG/libredwg/releases/tag/0.14
- License: GPL-3.0-or-later; see `COPYING`
- Win64 archive SHA-256:
  `1ad7e15344d20b3426c3435b078d82fb84b35062815946b2cca9c5fc9810fea8`
- Corresponding source archive SHA-256:
  `62ebb73b984f865960f20ed26619ea5f8789d5e3fd088fa40a2598384da81275`

The corresponding source archive and its upstream detached signature are kept
under `source/`. No LibreDWG source is linked into the Python application.

Included runtime files:

- `win64/dwgread.exe`
- `win64/libredwg-0.dll`
- `win64/libiconv-2.dll`
- `win64/libpcre2-8-0.dll`
- `win64/libpcre2-16-0.dll`
- `win64/README.txt`
