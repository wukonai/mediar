# mediar 的标志

mediar 编辑器（FilmCraft fork）的程序图标和字标都从这里的一个源文件生成（决策记录 #60，补丁 0006）。

- `mediar-mark.svg`：标志的源文件，512 × 512 的圆角方块（`rx=112`，和 FilmCraft 的图标格子一样）。**现在是临时标志**（深色方块、白色小写 m、一条橙色的「片段」），正式标志来了就换掉这个文件。
- `make_brand.py`：把源文件生成成编辑器要的全部文件，写进 FilmCraft 源码的 `assets/mediar/`：Windows `.ico`、macOS `.icns`（苹果的格子：1024 里方块占 824）、各尺寸 PNG、深色界面用的白字字标、浅色界面用的深字字标；顺带写每个文件的说明（`.attribution`）、`LICENSE.txt` 和 FilmCraft `ATTRIBUTION.md` 里的行。字标用 FilmCraft 自带的 Inter Bold。
- `render.cjs`：`make_brand.py` 用它在 Chromium 里把 SVG 截成透明底的 PNG（Node 版 Playwright）。

## 换成正式标志

1. 把正式标志存成 `editor/brand/mediar-mark.svg`（512 × 512，方块自带圆角和底色；小到 16 px 也要认得出）。只有 PNG 的话，先放进一个 SVG 的 `<image>` 里。
2. 在打好 0001–0005 的 FilmCraft 源码里重新生成，再重做补丁 0006：

```bash
python3 -I editor/brand/make_brand.py --fc <FilmCraft 源码目录>
```

```bash
cd <FilmCraft 源码目录> && git add -N assets/mediar && git diff --binary HEAD > <mediar>/editor/patches/0006-mediar-rename.patch
```

（第二步的 `HEAD` 是打好 0001–0005 以后的本地提交。）
