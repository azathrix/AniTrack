"""Launch a desktop GPU node; secrets persist locally and are never logged."""
import argparse
import sys
from pathlib import Path

import uvicorn

root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))

def main():
    from upscaler.runtime import MODEL_NAMES, InstanceLock, Settings, configure

    parser = argparse.ArgumentParser(description="番剧助手台式机超分节点")
    parser.add_argument("--host", default="127.0.0.1", help="NAS 远程连接时填写台式机局域网 IP")
    parser.add_argument("--port", type=int, default=8091)
    parser.add_argument("--engine", default="")
    parser.add_argument("--gpu", default="", help="Vulkan GPU 编号；不填由引擎自动选择")
    parser.add_argument("--model", choices=MODEL_NAMES, default="realesr-animevideov3", help="超分模型，6B 使用 realesrgan-x4plus-anime")
    args = parser.parse_args()
    try:
        with InstanceLock(root / "data/upscaler/node.lock"):
            configure(root, Settings(host=args.host, port=args.port, engine=args.engine, gpu=args.gpu, model=args.model))
            print(f"节点令牌保存在 {root / 'data/upscaler/node.token'}；在应用的 AI 超分设置中填写。")
            uvicorn.run("upscaler.server:app", host=args.host, port=args.port, workers=1)
    except (RuntimeError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
