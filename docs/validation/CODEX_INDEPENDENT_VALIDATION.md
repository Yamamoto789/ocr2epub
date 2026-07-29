# Codex 独立验收记录

日期：2026-07-30
平台：Windows 11，Python 3.12.13

## 范围与基线

- ChatGPT Pro 对话：https://chatgpt.com/c/6a6a4124-67d8-83ec-8be7-b34bd6e76160
- 初始仓库没有 Git 元数据、源码、包管理文件或远程仓库，只有测试 PDF。
- 测试 PDF：`resource/历史笔记.全两册 (高华).pdf`
- PDF：45,802,070 字节；SHA-256
  `A918F84664DD7B3379CDF952D629C3F5DFFA8D5E2F498DACFB53BDE7A6341FDB`
- 安全交接 ZIP：45,317,619 字节；SHA-256
  `F0D9436395B13EFBCA13DB12EE7277FBBE6E81058418A05FA58DD9EAD2253DB8`
- ChatGPT Pro 最终项目 ZIP：212,051 字节；SHA-256
  `4B83DAF2A538A30860AF81C1CA3AA72DDF73541BF5BD621533DF2A0186498BA2`
- Pro 最终 ZIP 含 116 个成员；115 条非自引用 manifest 记录全部通过字节数与
  SHA-256 复核。manifest 为 15,013 字节；SHA-256
  `D8DA3D6C2BC6FE177BDB20E46572D888671DF6C7690625E1FAD84FD21DFDCA97`。
- ZIP 内 wheel：56,031 字节；SHA-256
  `6E5D1B271113B0959E1C18506A2BB391A62D8D1D9906C8B6720C2E0F0E782255`。
- 交接包排除了 Git、依赖、构建产物、缓存、数据库、运行状态、浏览器状态和凭据；
  上传前的私钥、常见 API Key/Token 和敏感文件名扫描无发现。

项目自身的全书 `inspect` 结果：

- 1,232 页；
- 1,204 页有嵌入文字，28 页被判定为 OCR 候选；
- 1,232 页都有全页图像；
- 66 个层级书签；
- 嵌入文字总计 879,499 个字符。

没有执行 1,232 页完整转换；全书扫描仅提取结构、嵌入文字与页面图像信息。

## 实现概述

项目是 Python 3.11+ 离线优先 CLI。每个 PDF 页面成为 EPUB 3
`pre-paginated` 固定版式页面；全页扫描或确定性渲染是视觉权威层，文字以页坐标
XHTML 覆盖层保存，从而同时保留排版、插图、搜索和选择能力。

文字路径逐页决策：先评估嵌入文字的 Unicode、信息量、重复、乱码、边界框和字符量；
仅不合格且非空白的页面调用真实 Tesseract TSV OCR。QA JSON 保存嵌入文字、OCR、
最终选择、置信度、异常、图像哈希和 EPUB 合同结果。可选 LLM 复核只发送已标记页的
短文字片段，使用严格响应 schema，不发送图像或整页，也不自动改写正文。

远程 LLM 必须显式启用和列入主机白名单；非本机端点强制 HTTPS；拒绝 URL 凭据、
查询参数和重定向。API Key 仅从用户指定环境变量读取。命令型本地 LLM 以参数数组和
`shell=False` 执行。

## 要求 ChatGPT Pro 修正的问题

初次交付在 Pro 自有环境通过了它报告的门禁，但 Windows 独立验收发现：

1. `fsync_file()` 用只读描述符调用 Windows CRT `_commit`，导致真实转换和 7 个测试
   报 `OSError: [Errno 9] Bad file descriptor`；
2. `shlex.split(posix=False)` 保留引号，带空格 Windows 路径的本地 LLM 命令无法执行；
3. Ruff 11 项、Black 11 个文件、Mypy 57 项未通过；
4. 第一轮修正后仍有 Mypy 5 项错误：质量门禁异常行号类型 3 项，测试通过模块私有
   `util.os` 打补丁 2 项；
5. 质量门禁递归扫描被 Git 忽略的 `tmp/`，第三方 EPUBCheck 文件会造成格式假阳性。

Pro 随后把文件同步改为可写描述符，增加 Windows CRT 兼容且无 shell 的参数解析，
修复严格类型与格式问题，并增加 Windows 路径、引号、空参数、shell 元字符、未闭合
引号、同步失败和有界目录排除的回归覆盖。

## 独立门禁

最终源码实际通过：

- `python tools/quality_gate.py`：44 个文件、30 个 Python 文件、0 findings；
- `python -m compileall -q src tests tools`：通过；
- `python -m tabnanny src tests tools`：通过；
- Ruff 0.16.0 check：通过；
- Ruff 0.16.0 format check：30 个文件已格式化；
- Black 26.5.1 check：30 个文件不需修改；
- Mypy 1.20.2 strict：30 个源码文件，0 issues；
- Pytest 9.1.1：37 passed in 2.90s，包含真实 Tesseract 集成测试；
- `pip check`：无损坏或冲突依赖；
- 从最终源码重建本地 wheel：56,076 字节；SHA-256
  `B88A25AC51DC98C1FF5E1373213D27D1B055C3B73E82E544707213BC8AF616E8`；
- Pro 最终 wheel 在全新隔离虚拟环境中安装成功，`ocr2epub --version` 返回
  `0.1.0`，并能校验真实 OCR 样本 EPUB；
- 内部 EPUB ZIP/OPF/navigation/fixed-layout/资源/坐标合同：两组样本均
  0 错误、0 警告；
- W3C EPUBCheck 5.3.0：两组样本均 0 fatal、0 error、0 warning、0 info。

Pro 的原始门禁命令、stdout、stderr、退出码、工具版本、核心补丁和 wheel 复现证据
保存在 `acceptance_evidence/`。本节结果由 Codex 在 Windows 上独立重跑，不把 Pro
日志当作本地通过证据。

## 真实 PDF 与 OCR 验收

### 带嵌入文字的原书

对原书第 2、50、600 页转换，禁用 OCR 以验证嵌入文字路径：

- 3/3 页选择 `embedded`，质量分 1.0；
- 3/3 页使用确定性全页渲染，插图和视觉版面保留；
- 164 个可搜索坐标文字片段；
- 内部合同：0 错误、0 警告；
- EPUBCheck 5.3.0：0 fatal、0 error、0 warning、0 info。

Poppler 基准 PNG 与 EPUB 内 JPEG 尺寸均为 955×1477。像素差：

| 页码 | MAE | RMS |
| ---: | ---: | ---: |
| 2 | 2.1159 | 5.6087 |
| 50 | 3.0157 | 14.4935 |
| 600 | 6.2486 | 21.1218 |

人工并排检查第 600 页确认正文、脚注、页码、页眉和插图/图形内容位置一致；差异来自
抗锯齿和 JPEG 压缩，没有发现裁切、旋转或漏图。

### 没有文字层的真实中文页

从原书第 600 页栅格生成单页、零嵌入文字的 PDF：

- 输入：281,384 字节；SHA-256
  `94C73243A202FA539AD349D5E3C8A379DA6F27C81AE9D4655E2DE8F04BF54623`
- Tesseract：5.4.0.20240606；
- 训练数据：`chi_tra+eng`；
- 实际调用 OCR：是；
- 最终文字来源：`ocr`；
- 568 个页坐标文字片段；
- 平均 OCR 置信度：87.9267；
- 最终质量分：1.0；
- 内部合同：0 错误、0 警告；
- EPUBCheck 5.3.0：0 fatal、0 error、0 warning、0 info。

该置信度和结构门禁能发现低置信度、乱码、缺字、无坐标及异常页面，但不能证明所有
汉字逐字正确；这也是可选 LLM 标记复核存在的原因。

## 尚未验证与外部边界

- 未执行 1,232 页完整转换，因此没有验证整书耗时、峰值磁盘和所有 28 个候选页的
  实际 OCR 结果；
- 没有使用真实远程 LLM API Key 发出请求；已验证本地命令 provider、响应 schema、
  主机白名单、HTTPS、重定向和隐私边界；
- 只用内部检查器和 EPUBCheck 验证，没有逐一实测 Apple Books、Kobo、Kindle 等阅读器；
- PyMuPDF 是 AGPL 3.0/商业双许可证依赖，分发或闭源使用前必须完成许可证选择与审查；
- 没有部署、数据库迁移、线上配置变更或真实用户数据操作。

## Git 状态

- 仓库在验收通过后初始化为 `main`；
- 实现提交：`e3fcf1e2b3c9f3d14eab17e3611e0d45419a1fd3`；
- 初始目录没有 Git 远程，`git push origin main` 因不存在 `origin` 而失败；
- 没有创建远程仓库、PR 或部署，也没有扩大用户授权。
