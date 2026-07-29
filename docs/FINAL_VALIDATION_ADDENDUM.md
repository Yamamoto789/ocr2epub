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
