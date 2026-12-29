"""Build the latest FaceShip-mGPU dual-GPU renderer."""
import importlib.util
from pathlib import Path


def main():
    script = Path(__file__).resolve().parent / 'p61' / 'build.py'
    spec = importlib.util.spec_from_file_location('faceship_latest_build', script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.main()


if __name__ == '__main__':
    main()
