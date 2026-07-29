# ocr2epub 设计与验收报告

**版本：** 0.1.0
**验收日期：** 2026-07-30
**验收结论：** 本轮实际执行范围内通过；1,232 页全量 EPUB 转换未运行；EPUBCheck 5.3.0 因本地不可用而未运行。

## 1. 范围与结论

本项目是一个 Python 3.11+、离线优先的 PDF 到 EPUB 3 fixed-layout 转换器。实现并实际验证了两条生产路径：

1. 对已有可靠坐标文字层的 PDF，逐页复用嵌入文字及词框；
2. 对无文字层或嵌入文字质量不足的页面，逐页调用本地 Tesseract TSV OCR，并将像素词框归一化为 PDF 点坐标及 EPUB viewport 坐标。

每个 PDF 页对应一个独立 XHTML/SVG 页面。完整页面图像是视觉权威层，透明绝对定位词级 span 是搜索/选择层，因此不会把原书改造成失真的普通 reflow EPUB。逐页图像底图保留正文、插图、表格、装饰与页边关系；质量决策、OCR 来源、置信度、异常与汇总写入机器可读 QA JSON。

项目还包含：PDF 能力检查、坏页 fallback、视觉空白页识别、书签到 EPUB 导航映射、确定性打包、ZIP/OPF/nav/spine/manifest/资源与坐标合同验证、原子双文件提交、失败回滚、可选且隐私受控的 LLM 复核、CLI、测试、示例配置、许可证和第三方说明。

本次按交接指示**没有运行 1,232 页全量转换**。完整 PDF 只执行了逐页检查；真实转换覆盖五个跨书段代表页及一个真实零文字层 OCR 页。报告不会把代表页 smoke 描述为全量转换。

## 2. 输入完整性

| 项目 | 字节数 | SHA-256 |
|---|---:|---|
| `ocr2epub-handoff.zip` | 45,317,619 | `f0d9436395b13efbca13db12ee7277fbbe6e81058418a05fa58dd9ead2253db8` |
| 测试 PDF | 45,802,070 | `a918f84664dd7b3379cdf952d629c3f5dffa8d5e2f498dacfb53bde7a6341fdb` |
| `TASK_BRIEF.md` | 5,992 | `0aa506078c4ed92d68eb07f03b878c160ae36dd665e02f407170431754442d03` |
| `BASELINE.txt` | 388 | `4c902dcd236f1e206eb4e0afa9dac2e6e2dc555007872f0555eab088f89f9a05` |

测试 PDF 的字节数、SHA-256 和 1,232 页页数与交接基线一致。

## 3. 架构设计与主要取舍

### 3.1 固定版式双平面

视觉平面使用完整页面图像；搜索平面使用透明、可搜索、带坐标的词级文字。两层共享同一 viewport：

```text
viewport_px = round(page_points * image_dpi / 72)
```

嵌入文字框由 PyMuPDF 提取。旋转页的词框先通过页面旋转矩阵映射到显示坐标。Tesseract TSV 的像素词框按实际 OCR 图像宽高分别缩放回 PDF 点坐标，再映射为 CSS 像素，避免非等比或取整误差造成漂移。

### 3.2 页面图像和插图完整性

`image_source=auto` 只有在以下条件同时满足时才直接复用 PDF 内嵌整页图：单一图像、轴对齐、近整页、无软遮罩、无注释，并且低分辨率合成结果与完整 MuPDF 页面渲染足够等价。若页面有可见矢量、文字或其他叠加内容，系统改为渲染整页，防止直接抽图遗漏覆盖层。插图已经包含在页面底图中，不拆出重复放置。

### 3.3 逐页文字来源判定

每页分别评估嵌入文字候选和 OCR 候选。质量指标包括字符数、可打印率、控制字符、替代字符、私用区字符、CJK 比例、重复行、非空白重复字符、异常空格、疑似乱码、词框有限性、页面边界覆盖及 OCR 置信度。

缺少坐标词框会被视为严重异常：只有无坐标纯文本不能满足可搜索坐标层合同。嵌入文字为空或严重异常时，先做低 DPI 视觉空白检测；视觉空白页保留底图、来源标为 `none`、不浪费 OCR。非空白页才调用真实 OCR 后端。OCR 返回零词时不会伪装成成功的 OCR 文字层，而会记录 `ocr_returned_no_words` 并保持可验收失败/降级状态。

### 3.4 真实本地 OCR 后端

本地后端调用 Tesseract TSV 输出，不使用 mock 替代生产路径。`doctor` 会检查二进制、版本和 requested traineddata。缺少 Tesseract 或语言数据时，CLI 给出可操作错误并在安装输出前失败；不会静默生成看似成功但无搜索层的 EPUB。

### 3.5 EPUB 3 fixed-layout 与内部合同

打包器保证：

- `mimetype` 是 ZIP 第一项、header offset 为 0、且不压缩；
- OPF 3.0 包含 fixed-layout rendition metadata、完整 manifest 和 spine；
- 每页使用唯一 XHTML、唯一页面图像和共享 CSS；
- `nav.xhtml` 包含目录、page-list 与 landmark；
- 资源路径为安全 POSIX 相对路径；
- 输出标识、成员顺序、时间戳、JSON 排序及压缩参数确定化。

内部合同不止检查 ZIP 能否打开，还检查 CRC、重复成员、加密、符号链接、路径穿越、安全 XML 解析、OPF identifier、媒体类型、spine/nav 目标、每页 viewport/SVG/图片/文字层、有限且在页内的坐标，以及未登记资源。

### 3.6 流式处理、复现与原子失败

PDF 文档保持打开，但每次只处理当前页、当前 OCR 图和当前页面图像，不把 1,232 页全分辨率内容同时放入内存。页面资源按块写入 ZIP，OCR 临时图识别后删除，QA 只保留紧凑元数据，页面循环会主动收缩 MuPDF 缓存。

输出 UUID 由输入 SHA-256 和影响输出的配置派生。同一输入、配置、依赖和 OCR 版本可生成字节一致的 EPUB 和 QA JSON。

EPUB 与 QA 先写入同目录随机暂存文件。EPUB 必须通过内部合同后才能安装；已有输出先移入 rollback，QA 先安装、EPUB 最后安装。任一步失败都会删除新文件并恢复旧文件，不留下成功命名的半成品。

### 3.7 可选 LLM 复核的隐私边界

LLM 默认关闭，不参与核心转换。启用后只发送被标记页的有限短文本片段，不发送页面图片、整页、整本 PDF、文件路径、PDF 字节或 API Key。公开配置和 QA 会隐藏 command/endpoint 原文。远程 endpoint 必须为明确 HTTP(S) URL；非本地必须 HTTPS；禁止 URL 凭据、查询参数和 fragment；要求精确 host allow-list；拒绝重定向并限制响应大小。返回结果经 Pydantic 严格结构校验，默认只写入 QA，不允许模型任意改写源文字。

## 4. 完整 1,232 页检查

使用当前源码遍历了全部 1,232 页。该操作是能力盘点和候选页识别，**不是全量 EPUB 转换**。

| 指标 | 实测值 |
|---|---:|
| 总页数 | 1,232 |
| 含可提取嵌入文字页 | 1,204 |
| 含整页扫描图页 | 1,232 |
| 嵌入文字累计字符 | 879,500 |
| 需 OCR/进一步判定的候选页 | 28 |
| 477.10 x 738.25 pt | 637 页 |
| 476.90 x 766.30 pt | 595 页 |
| PDF 原始目录条目 | 66 |
| 遍历耗时 | 26.30 s |
| 峰值常驻内存 | 269,280 KiB |

任务简报中的字符总数和书签数是约数/不同口径；当前 PyMuPDF 1.26.7、坐标文字提取和 `get_toc()` 实测分别为 879,500 字符与 66 个 1-3 级目录条目。报告保留差异，不强行改写成一致。

由于未运行全量转换，28 个候选页没有全部执行 OCR fallback。完整检查的 JSON、命令、stdout/stderr 和资源用量保存在验收证据包中。

## 5. 验收中确认并修复的缺陷

1. **旋转页坐标：** 嵌入词框过去未映射到旋转后的显示坐标；现使用页面旋转矩阵转换，并增加回归测试。
2. **直接抽取整页图遗漏叠加层：** 过去可能漏掉可见矢量/文字覆盖；现加入低分辨率视觉等价检查，不等价时强制整页渲染。
3. **OCR 零词伪成功：** OCR 返回空结果时过去可能形成空的 `ocr` 来源；现改为 `none` 并记录明确原因。
4. **无坐标纯文本：** 即使存在文本，只要缺少有限、页内坐标词框，就不能被选为可搜索层。
5. **视觉空白页：** 空白页不会被误计为坏 OCR 页；保留底图并跳过 OCR。
6. **连续空格误报：** 重复字符规则仅匹配非空白字符，长空白不再触发乱码告警。
7. **LLM 配置泄露边界：** QA/公开配置脱敏 command 和 endpoint；远程 URL 拒绝凭据、查询和 fragment。
8. **双文件暂存与回滚：** 补齐第二暂存文件预留失败、EPUB 安装失败及目录 fsync 不支持等路径的清理/恢复行为。

## 6. 实际门禁结果

| 门禁 | 实际结果 |
|---|---|
| `compileall` | 通过 |
| `tabnanny` | 通过 |
| 项目自带保守格式/静态/注解门禁 | 38 文件、28 个 Python 文件、0 finding |
| pytest | 31 passed，6.79 s |
| 标记为真实外部程序集成测试 | 3 passed，28 deselected，3.64 s |
| 覆盖率 | 73%，31 passed，7.41 s |
| 项目声明依赖版本范围 | 通过 |
| EPUB ZIP/OPF/nav/spine/manifest 合同 | 通过 |
| 复现性 | EPUB 和 QA 均字节一致 |
| 原子失败 | 返回码 2；无成功命名或 partial/rollback 残留 |

当前环境没有 Ruff、Black、Mypy、Pyright、Pyflakes、isort、Pylint 或 EPUBCheck。按交接要求没有继续安装。项目自带门禁会检查保守格式规则、静态错误、函数注解完整性和运行时类型提示可解析性，但**不声称等价于 Mypy/Pyright 的全程序类型推断**。标准工具配置仍保留在 `pyproject.toml`，可在普通开发环境补跑。

全局 `pip check` 报告一个预存且与本项目无直接依赖关系的冲突：`moviepy 2.2.1` 要求 `pillow<12`，当前环境 Pillow 为 12.2.0。项目自身声明并实测满足 `Pillow>=10,<13`；该全局环境警告没有被隐藏。

## 7. 已有文字层 PDF 的真实代表页 E2E

从所附 1,232 页 PDF 选择第 2、9、615、900、1232 页，覆盖前部、目录附近、中部、第二册及末页，也覆盖两种页面尺寸。五页均实际使用嵌入坐标文字层，没有调用 OCR。

| 原 PDF 页 | 文字来源 | 坐标 span | 图像策略 |
|---:|---|---:|---|
| 2 | embedded | 68 | rendered |
| 9 | embedded | 35 | embedded |
| 615 | embedded | 39 | embedded |
| 900 | embedded | 33 | embedded |
| 1232 | embedded | 23 | embedded |

合计 198 个坐标 span。输出 EPUB 内部合同有效，无错误、无警告；ZIP 第一项为未压缩 `mimetype`。代表页 EPUB 为 572,288 bytes，SHA-256：

```text
d949bda06310e9816070d8ff4a63a791130752de1653dfca24fde38bccac5beb
```

### 7.1 视觉保真验证

验证脚本读取实际打包的 XHTML/SVG，把实际 EPUB 页面图像嵌回 SVG，用 CairoSVG 渲染，再与同 viewport 下的 PyMuPDF 原 PDF 页渲染比较。阈值为：MAE <= 6.0、灰度 SSIM >= 0.95、2 像素容忍暗色 F1 >= 0.99。

| 页 | MAE | SSIM | 2 px 容忍暗色 F1 | 结果 |
|---:|---:|---:|---:|---|
| 2 | 2.155169 | 0.974901 | 0.999648 | 通过 |
| 9 | 0.971097 | 0.995707 | 1.000000 | 通过 |
| 615 | 2.203134 | 0.990029 | 1.000000 | 通过 |
| 900 | 4.621370 | 0.971621 | 1.000000 | 通过 |
| 1232 | 3.254866 | 0.981148 | 1.000000 | 通过 |

五页全部通过。验收证据包包含源 PDF render、EPUB SVG render、4x 绝对差异图和 montage；人工检查未发现插图缺失、裁切或错位，差异主要来自缩放和字形抗锯齿。

## 8. 零文字层 PDF 到真实 Tesseract OCR E2E

从原书第 13 页以 220 DPI 栅格化，再创建只含一张图片、无任何文字对象的单页 PDF。转换前验证：1 页、可提取文字字符数 0、坐标词数 0、嵌入图片 1。随后调用本地 `/usr/bin/tesseract` 5.5.0、`chi_tra+eng` 执行真实 TSV OCR；没有 mock、stub 或预写 OCR 结果。

结果：

- 最终来源：`ocr`；
- 确实尝试 OCR：是；
- 坐标词/span：416；
- OCR 字符：948；
- 平均置信度：89.043553；
- 与原页嵌入文字归一化序列相似度：0.949625；
- 质量分：1.0；无选中异常；
- 内部 EPUB 合同：有效，无错误、无警告。

零文字层 fixture PDF：416,327 bytes，SHA-256：

```text
a242c9235435fe792113b398a7eff0a597a3181ac98c2270b902c4a616ecc82c
```

真实 OCR EPUB：404,894 bytes，SHA-256：

```text
2bcf9939278ba3af35499e0c02c3be60038f75de14dc0c577c2954f28069aa7e
```

## 9. EPUB ZIP 完整性、复现性和原子失败

两份 E2E EPUB 均通过 Python `ZipFile.testzip()` 与 `unzip -t`。首项均为 `mimetype`，compression type 0，header offset 0，内容精确为 `application/epub+zip`。已有文字层 EPUB 含 15 个成员；真实 OCR EPUB 含 7 个成员。

五页代表转换重复运行后：

- EPUB SHA-256 前后相同；
- QA JSON SHA-256 前后相同；
- 两者均逐字节一致。

真实原子失败测试请求一个确定不存在的 Tesseract traineddata 语言：CLI 返回 2，不生成最终 EPUB/QA，不残留 partial 或 rollback 文件。单元测试另覆盖已有输出恢复、EPUB 安装中途失败回滚及第二暂存文件预留失败清理。

## 10. 构建与安装验证

在禁止索引访问的条件下构建 wheel，并安装到独立 target：

```bash
PIP_NO_INDEX=1 python -m pip wheel . --no-deps --no-build-isolation -w dist
PIP_NO_INDEX=1 python -m pip install --no-deps --target INSTALL_TARGET \
  dist/ocr2epub-0.1.0-py3-none-any.whl
```

安装后的包实际运行了：

- `python -m ocr2epub --version`；
- `doctor --ocr-languages chi_tra+eng`；
- 对真实零文字层 fixture 的 Tesseract 转换；
- 对生成 EPUB 的内部合同检查。

最终 wheel 的字节数和 SHA-256 以交付清单为准。

## 11. EPUBCheck 与未验证项

本地有 Java 21，但没有 `epubcheck` 命令或 `epubcheck*.jar`，因此 EPUBCheck 5.3.0 **未运行**。没有通过网络、apt 或其他安装流程获取它。内部合同覆盖本项目要求的 ZIP/OPF/nav/spine/manifest/资源路径和坐标约束，但不声称等价于 W3C EPUBCheck。

明确未验证项：

- 1,232 页 full EPUB conversion 及 28 个候选页的全量 OCR；
- Windows/macOS 实机运行；
- 多款商业阅读器对透明 CJK 坐标文字层的搜索/选择一致性；
- 真实远程 LLM 服务调用；仅测试本地命令 provider、结构 schema、host allow-list、脱敏和失败降级；
- 自动语言检测、手写识别和复杂几何变形矫正。

## 12. 实际命令摘要

```bash
PYTHONPATH=src python tools/quality_gate.py --root .
python -m compileall -q -f src tests tools
python -m tabnanny src tests tools
PYTHONPATH=src python -m pytest -q --strict-config --strict-markers
PYTHONPATH=src python -m pytest -q -m integration
PYTHONPATH=src python -m pytest --cov=ocr2epub --cov-report=term-missing
PYTHONPATH=src python -m ocr2epub inspect source.pdf --output inspection.json
PYTHONPATH=src python -m ocr2epub convert source.pdf attached-representative.epub \
  --qa-report attached-representative.qa.json --pages 2,9,615,900,1232 \
  --language zh-Hant --ocr-languages chi_tra+eng
PYTHONPATH=src python -m ocr2epub check attached-representative.epub
PYTHONPATH=src python -m ocr2epub convert image-only-source-page-13.pdf real-tesseract.epub \
  --qa-report real-tesseract.qa.json --ocr-languages chi_tra+eng
PYTHONPATH=src python -m ocr2epub check real-tesseract.epub
PIP_NO_INDEX=1 python -m pip wheel . --no-deps --no-build-isolation -w dist
```

未经删改的命令、stdout/stderr、退出码、QA JSON、合同结果、视觉指标、渲染图、复现性、原子失败、完整 PDF 检查和构建安装证据均保存在完整项目 ZIP 的 `acceptance_evidence/` 目录中。

## 13. 最终判断

在本轮真实执行范围内，项目满足以下核心要求：

- EPUB 3 fixed-layout 逐页视觉底图；
- 插图和页面可见内容完整；
- 坐标化可搜索文字层；
- 已有 OCR/嵌入文字的逐页质量判定与坏页 fallback；
- 纯扫描 PDF 的真实本地 Tesseract OCR；
- 机器可读逐页 QA；
- 默认关闭、最小披露、结构化验证的可选 LLM 复核；
- 面向大文件的逐页流式处理；
- 确定性输出、原子失败与 EPUB 内部合同测试。

验收保留两个清楚条件：**未运行 1,232 页全量转换；本地缺少 EPUBCheck 5.3.0，故未执行外部标准校验。**

<!-- FINAL_RESUME_VALIDATION_ADDENDUM -->

# 最终受限复验补充报告

**日期：** 2026-07-30
**范围：** 恢复中断任务后的进程诊断、项目完整性复核、门禁、最多 3 页已有文字层 E2E、1 页真实 Tesseract E2E 和 EPUB 合同验证。
**硬边界：** **未运行 1,232 页 full conversion。**

## 1. 中断任务诊断

- 当前恢复时没有发现正在运行的全书转换。
- 中断的“Running Real-Text EPUB Conversion Checks”没有留下可对应的完整命令、stdout/stderr 或退出码，因此无法精确重建 30 分钟卡点。
- 源码检查确认：`--pages` 写入 `page_expression`，`parse_page_expression()` 只返回显式页号，`convert_pdf()` 的主循环仅枚举 `selected_pages`；不存在转换前遍历 1,232 页的全书循环。
- 恢复期间实际观察到来自其他中断验证目录的孤儿进程，包括重复的单页 Tesseract 作业；没有观察到 all-page convert。它们会造成 CPU 竞争和外层会话等待。
- 因此，证据不支持“误跑全书”或“页参数无效”。更可能是外层执行/会话控制卡住并叠加重复 OCR 进程竞争；由于原始中断日志缺失，该判断明确为推断，不冒充确定事实。

## 2. 项目完整性与门禁

- 必备项目路径检查：24 项，缺失 0；源码模块、测试、文档、许可证、示例配置、wheel 和质量门禁均存在。
- `quality_gate.py`：格式、静态和注解/运行时类型解析全部通过，0 findings。
- `compileall`：退出码 0。
- `tabnanny`：退出码 0。
- `pytest --strict-config --strict-markers`：**31 passed in 11.14s**。
- Ruff、Black、Mypy、Pyright、Pyflakes、Flake8、Pylint、BasedPyright、isort 均不在现有 PATH；未安装、未继续搜索。
- EPUBCheck 5.3.0 不在现有 PATH；未运行，也未安装或联网搜索。
- 首次复验误用了项目内空 `.venv`，缺少依赖；原始失败日志保留在 `resume-20260730-first-attempt-wrong-venv/`。随后改用已存在且此前验证成功的 `/opt/pyvenv/bin/python`，未安装任何包。

## 3. 已有文字层 PDF：3 页真实 E2E

命令明确选择 `--pages 2,50,600`，同时通过操作系统 `timeout` 限制 300 秒，并关闭 OCR，避免把 OCR 运行时间混入文字层 E2E。

- 转换退出码：0；用时：6.87 秒。
- QA 输入总页数：1232；实际 selected pages：3。
- 逐页 progress 的 `selected_count` 均为 3，页码依次为 2、50、600。
- 三页文字来源均为 `embedded`，三页 `attempted_ocr=false`。
- 坐标文字 span：164。
- 内部 EPUB 合同：有效，错误 0；`unzip -t`：退出码 0。
- EPUB：337,768 bytes，SHA-256 `d3a5d844be26b91e3e261181fcaa43a419e107b670f3b8c0b2e9710e25a85d77`。
- QA JSON：11,853 bytes，SHA-256 `da1a0e63395f33beee2286ecb3a76dfc7f73a6ddfc8501d4b2467a28f5375740`。

该结果直接证明本轮 `--pages` 生效，转换没有处理全书。

## 4. 无文字层 PDF：1 页真实 Tesseract E2E

使用 58,224-byte 单页小夹具；夹具仅含 1 张图像、0 个可提取字符。命令明确指定 `--pages 1`，并由操作系统 `timeout` 限制 300 秒。

- 转换退出码：0；用时：4.19 秒。
- 实际 OCR 后端：Tesseract 5.5.0，语言 `eng`，PSM 6；不是 mock。
- 选择来源：`ocr`；`attempted_ocr=true`。
- OCR 词框：11；字符：65；平均置信度：95.6418。
- 识别文本：`REAL TESSERACT OCR YEAR 2026 IMAGE ONLY PDF COORDINATE TEXT LAYER`。
- 内部 EPUB 合同：有效，错误 0；`unzip -t`：退出码 0。
- EPUB：40,744 bytes，SHA-256 `9f785da4a3db5bba9abd21c3f8318213c2d881799883d741fe1f81cf64c5cbad`。
- QA JSON：5,989 bytes，SHA-256 `416a8d5339b274043f7aa7d0977412805da096aec8230c1ee3ab9310615f430a`。

## 5. 缺陷与修复结论

本轮没有发现 CLI 页选择、转换循环、Tesseract fallback 或 EPUB 合同方面的源码缺陷，因此没有为追求“有修改”而改动业务源码。实际修正的是验证环境选择：从缺依赖的空 `.venv` 切换到现成可用 Python 环境。所有失败与成功日志均保留。

## 6. 最终边界

- **未运行 1,232 页 full conversion。**
- 没有宣称 EPUBCheck 5.3.0 已通过。
- 没有把内部质量门禁冒充 Ruff/Black/Mypy/Pyright。
- 沙箱中没有找到字面为 `16 passed` 的旧日志；旧证据目录未删除，本轮新增并可核验的完整 suite 结果为 31 passed。
