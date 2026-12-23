"""将本地 ZIP 编码为 check_plugin_zip 参数，不发送请求或解压文件。"""

import argparse
import base64
import io
import json
import zipfile
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="已核对内容的插件 ZIP 文件")
    args = parser.parse_args()
    limit = 512 * 1024
    try:
        with args.archive.open("rb") as source:
            raw = source.read(limit + 1)
    except OSError as exc:
        parser.error(str(exc))
    if len(raw) > limit or not zipfile.is_zipfile(io.BytesIO(raw)):
        parser.error("请选择不超过 512 KiB 的 ZIP 文件")
    payload = {"archive_base64": base64.b64encode(raw).decode("ascii")}
    print(json.dumps({"name": "check_plugin_zip", "arguments": payload}))


if __name__ == "__main__":
    main()
