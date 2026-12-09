# python-build-standalone 静态链进 Python 的库的许可原文

macOS 的 Python（组件清单 `python` 的 mac-arm64、mac-x64，python-build-standalone 发布 20261201 的 `install_only` 包）里静态链进去的库。包里只带 CPython 自己的 `lib/python3.12/LICENSE.txt`，这些库的许可原文不在包里，`packaging/notices.py` 按组件清单 `python` 的 `notice.bundles` 从这里拷进许可声明的 `licenses/`（开发文档 R-3，决策记录 #117）。

原文一个字没改，取自 https://github.com/astral-sh/python-build-standalone 仓库根目录（提交 300a1c2ae5e1c3b5f34b4e26f7e19aa3fa03b44a，2026-12-02 取）。哪些库：仓库 `cpython-unix/targets.yml` 里 `aarch64-apple-darwin`、`x86_64-apple-darwin` 的 `needs`（去掉 autoconf、m4、pkgconf 这几个只在编译时用的），版本和许可见 `pythonbuild/downloads.json`；12-03 CI 在装好的 Python 里读到的 OpenSSL 3.5.10、SQLite 3.54.1、mpdecimal 4.0.0、Tcl/Tk 9.0 和它对得上。

| 文件 | 库 | 版本 | 许可 | sha256 |
|---|---|---|---|---|
| `LICENSE.bzip2.txt` | bzip2 | 1.0.8 | bzip2-1.0.6 | `1f38bbc7caacafd65169276d759c0d88c991b753b643ce35d0e45ea1971dd441` |
| `LICENSE.expat.txt` | expat | 2.11.0 | MIT | `122f2c27000472a201d337b9b31f7eb2b52d091b02857061a8880371612d9534` |
| `LICENSE.libffi.txt` | libffi | 3.8.2 | MIT | `deaf3a42effb551a5b140fa9afefed183a27f1341c6d1bf430d106a5e6931fc0` |
| `LICENSE.mpdecimal.txt` | mpdecimal | 4.0.0 | BSD-2-Clause | `669512af7219f58be03a398766d7c9da11a3b3df9d3f05cb74c5ceca25c8da3b` |
| `LICENSE.openssl-3.txt` | openssl-3.5 | 3.5.10 | Apache-2.0 | `7d5450cb2d142651b8afa315b5f238efc805dad827d91ba367d8516bc9d49e7a` |
| `LICENSE.sqlite.txt` | sqlite | 3540100 | 公有领域 | `38bef3d28b24f145ea293bd3b6eb4b20396982abc8303128fb493986ea5bc719` |
| `LICENSE.tcl.txt` | tcl | 9.0.4 | TCL | `c0a69a2bfd757361ec7e6143973b103c90409316b49e9c88db26ad6388e79f16` |
| `LICENSE.tcl.txt` | tk | 9.0.4 | TCL | `c0a69a2bfd757361ec7e6143973b103c90409316b49e9c88db26ad6388e79f16` |
| `LICENSE.libuuid.txt` | uuid | 1.0.3 | BSD-3-Clause | `122ee1f7e258f2c3c0e538a75c037684f420454bf3850ddc74ce750bbf5fe86b` |
| `LICENSE.liblzma.txt` | xz | 5.8.4 | 0BSD | `9a4062de0a2c388a98cf35a35d348b62fa97c838a71c3c28ee1a2d7d0a565b02` |
| `LICENSE.zstd.txt` | zstd | 1.6.0 | BSD-3-Clause | `7055266497633c9025b777c78eb7235af13922117480ed5c674677adc381c9d8` |
