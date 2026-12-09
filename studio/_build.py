"""发行版的构建常量。仓库里的这一份是开发用的；`packaging/build.py` 出安装包时会生成一份覆盖它。

RELEASE 为真时（`studio/auth/entitlement.py`、`scripts/mediar.py` 读它）：
- 一律强制校验租约，`MEDIAR_DEV_MODE`、`MEDIAR_ENFORCE_AUTH` 不起作用；
- 验签公钥只认 LEASE_PUBLIC_KEY_PEM 和被 ROOT_PUBLIC_KEY_PEM / LEASE_PUBLIC_KEY_PEM 签过的公钥列表里的
  （开发文档 B-5，studio/auth/keys.py），环境变量和首次信任都不认。两个至少填一个；填根钥，Hub 换签名钥不用发新包。
"""
RELEASE = False
EDITION = "cn"              # 编译期封印发行区域："cn"（中国大陆）或 "global"（国际预留）
BRAIN_API_BASE = ""         # 云端大脑 API 根地址覆盖；留空按 EDITION 自动封印（cn -> https://mediar.wukonai.cn/api）
LEASE_PUBLIC_KEY_PEM = ""   # Hub 的验签公钥（PEM）
ROOT_PUBLIC_KEY_PEM = ""    # 根公钥（PEM）：根私钥离线保存，只用来签 Hub 的公钥列表（python3 -m hub.keys sign-root）
DEFAULT_HUB = ""            # Hub 地址；留空时默认走 WUKON-LIC 授权中心与云端大脑服务
UPDATE_URL = ""             # 版本清单 releases.json 的地址（mediar update 查它，studio/updater.py）；发行版填下载站
