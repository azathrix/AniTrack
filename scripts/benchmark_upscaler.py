"""Compare a saved baseline with the new pipeline on an isolated six-second clip."""
import importlib.util
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))


def main():
    from upscaler.engine import probe, process
    from upscaler.runtime import Settings, configure
    work = root / ".artifacts/upscale-benchmark"
    work.mkdir(exist_ok=True)
    configure(root, Settings())
    source = work / "sample.mp4"
    demo = root / "data/upscaler/bin/onepiece_demo.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(demo), "-t", "6", "-vf", "scale=640:360,setsar=1",
        "-c:v", "libx264", str(source)], check=True)
    spec = importlib.util.spec_from_file_location("baseline", root / ".artifacts/engine_before_pipeline.py")
    baseline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(baseline)
    results = []
    for name, function, options in (("baseline", baseline.process, Settings()),
            ("pipeline_cpu", process, Settings(encoder="libx264", cpu_preset="medium")),
            ("pipeline_auto", process, Settings())):
        configure(root, options)
        folder = work / name
        folder.mkdir(exist_ok=True)
        started = time.monotonic()
        metrics = {}

        def report(progress, message, details=None, metrics=metrics):
            if details:
                metrics.update(details)

        function(source, folder / "output.mp4", 1080, threading.Event(), report)
        result = {"name": name, "seconds": round(time.monotonic() - started, 2), "metrics": metrics,
            "output_size": (folder / "output.mp4").stat().st_size}
        result["video"] = [{key: stream.get(key) for key in ("width", "height", "nb_frames", "codec_type")}
            for stream in probe(folder / "output.mp4")["streams"]]
        results.append(result)
        print(json.dumps(result, ensure_ascii=False), flush=True)
        (work / "results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False), "utf-8")


if __name__ == "__main__":
    main()
