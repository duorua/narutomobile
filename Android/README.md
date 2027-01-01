# Android 客户端

外壳是 [MaaFwApp](https://github.com/Aliothmoon/MaaFwApp) 子模块。
`interface.json` 在 `assets/`，agent 在仓库根，Gradle 只能从一个目录 include，所以先摊成 `Android/pi-root/`。

## 首次

```bash
git submodule update --init Android/MaaFwApp
python tools/prepare_android_pi.py
python Android/MaaFwApp/scripts/setup_maa_framework.py --abi arm64-v8a --tag v6.1.0-rc.1
python Android/MaaFwApp/scripts/build_agent_bundle.py --out Android/agent-dist \
    --core-tag 3.13.15-maafw6.1.0-rc.1 \
    --requirements requirements.txt \
    --exclude ruff --exclude pillow --exclude opencv-python --exclude win32-setctime --exclude colorama --exclude jeepney \
    --require pillow==11.0.0 --extra-index-url https://chaquo.com/pypi-13.1/
```

Android 公开包和内部验证包都使用 NCNN CPU。MaaFwApp 从 `Android/profile.yaml` 的 `inference: ncnn` 选择后端。脚本从 MaaCommonAssets 的固定提交下载 PP-OCRv6 small 的模型和字典，逐文件校验后放入 `Android/pi-root/resource/base/model/ocr/`。

桌面端仍使用原有的 ONNX 下载流程。

在 `Android/MaaFwApp/local.properties` 里写（子模块自己的，不进 git）：

```properties
sdk.dir=<Android SDK>
pi.profile=../profile.yaml
build.debugAbi=arm64-v8a
```

## 出包

```bash
# 改了 assets / agent 源码
python tools/prepare_android_pi.py

# 已连接设备
./Android/MaaFwApp/gradlew.bat -p Android/MaaFwApp :app:installDebug

# 正式包：本地 release 默认支持 arm64-v8a + x86_64；发版 CI 只产出 arm64-v8a 的 APK
# 本地只打单架构时，在 local.properties 里写 build.releaseAbi=<abi>，
# 并把 MaaFramework / agent 也只铺该 ABI（--abi <abi>）
python Android/MaaFwApp/scripts/setup_maa_framework.py --tag v6.1.0-rc.1
./Android/MaaFwApp/gradlew.bat -p Android/MaaFwApp :app:assembleRelease
```

包名是 `com.aliothmoon.maafw.man`。桌面端的 `child_exec` 不参与，解释器是配方里的 `bin/python3`。

签名读环境变量，缺了就打未签名包：`KEYSTORE_PATH`、`KEYSTORE_PASSWORD`、`KEY_ALIAS`、`KEY_PASSWORD`。也可写进子模块的 `local.properties`，环境变量优先。

CI：

- `.github/workflows/android-ci.yml`：相关路径的日常 push / PR 构建 `internal` Debug 包和 `internal` Release 包
- `.github/workflows/android-release-build.yml`：手动运行时只构建 `internal` Android Release Artifact，不创建 GitHub Release
- `.github/workflows/release.yml`：推送 `v*` tag 后统一并行构建桌面端和 Android `public` 包，并创建公开 GitHub Release

Android Release 会把 APK 与 `mapping.txt` 分别上传为 Actions Artifact；统一公开发版只包含 APK，不公开 mapping。未配置签名 Secrets 时 workflow 会给出警告并成功生成 unsigned Release APK。

仓库 Secrets（release）：`ANDROID_KEYSTORE_BASE64`（keystore 的 base64）、`KEYSTORE_PASSWORD`、`KEY_ALIAS`、`KEY_PASSWORD`。

`pi-root/` 和 `agent-dist/` 不进 git。升外壳：

```bash
git -C Android/MaaFwApp fetch
git -C Android/MaaFwApp checkout origin/main
git add Android/MaaFwApp
```
