# 语音输入发布流程

每次完成程序修改，在验证后同步源码并发布新版本。仅维护发布流程时不重复发布相同程序。

1. 将本机验证通过的通用修复放入项目源文件，检查差异。禁止打包个人配置、密钥、日志、校准数据、录音及听写内容。
2. 递增 VERSION（默认补丁版本），同步 README.md 下载链接、使用教程.md 的版本及操作说明、RELEASE.md 的改动和对应版本链接。
3. 执行相关回归测试和 `/usr/bin/python3 tests/check.py`。仅暂存本次文件，核对 git diff --cached 和 git ls-files，执行 `/usr/bin/python3 package_release.py` 及 `(cd dist && sha256sum -c SHA256SUMS)`。
4. 提交后创建与 VERSION 对应的 vX.Y.Z 新标签，使用 git push --atomic 将 main 和该标签一起推送到 origin。不得覆盖已有标签。GitHub Actions 会构建并发布。
5. 等待发布任务结束，核对最新 Release 标签、完整包、源码包、Guide-zh-CN.md 和 SHA256SUMS，并比对本地及远端 SHA-256。报告版本号和下载、教程链接。失败时排查并明确未完成项。
