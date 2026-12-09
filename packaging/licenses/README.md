# 标准许可文本

`packaging/notices.py` 给「包里没带许可文件」的 Rust 包补的标准文本（开发文档 X-3）。只放原文，不改一个字：

| 文件 | 来源 | sha256 |
|---|---|---|
| `Apache-2.0.txt` | crates.io 上 139 个包共用的同一份 Apache License 2.0 原文（取自 ahash 0.8.12 的 `LICENSE-APACHE`） | `a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2` |
| `MPL-2.0.txt` | Mozilla 官方 `https://www.mozilla.org/media/MPL/2.0/index.txt`（2026-12-02 取） | `3f3d9e0024b1921b067d6f7f88deb4a60cbe7a78e76c64e3f1d7fc3b779b9d04` |
| `BSL-1.0.txt` | Boost Software License 1.0 原文（取自 error-code 3.4.0 的 `LICENSE`，和 clipboard-win 同一个作者） | `c9bff75738922193e67fa726fa225535870d2aa1059f91452c411736284ad566` |
| `MIT.template.txt` | MIT 原文（取自 alsa-sys 0.3.1 的 `LICENSE`），只把版权行换成 `{copyright}` | `99493557a5cfac8f4aedb206bcdd43943512e70fb6f4d890435188be31a1fa54` |

「MIT OR Apache-2.0」又没带许可文件的包按 Apache-2.0 附（MIT 的原文里要写版权人）。只按 MIT 发布、又没带许可文件的包（objc2、webview2-com 这几族），
用 `MIT.template.txt`、版权行按包的 Cargo.toml `authors` 填（去掉邮箱）；没写 authors 的按 `copyright_holders.json`
（按包的仓库地址对，版权人照抄上游仓库许可文件，每条写出处和核的日期），在 `THIRD_PARTY_NOTICES.md` 里单列。都对不上的列进「还缺」，
CI 的 `--strict-editor` 会因此失败：新加的依赖要人去上游看一眼，补进 `copyright_holders.json`。
