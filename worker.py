"""Console-mode worker; launched invisibly by the desktop controller."""
import argparse
import importlib.metadata
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from runtime_paths import BASE_DIR


def prepare_audio_path():
    candidates = [BASE_DIR / 'FFmpeg' / 'bin', BASE_DIR / 'FFmpeg']
    selected = None
    for folder in candidates:
        if (folder / 'ffmpeg.exe').is_file() and (folder / 'ffprobe.exe').is_file():
            os.environ['PATH'] = str(folder) + os.pathsep + os.environ.get('PATH', '')
            selected = folder
            break
    # PyInstaller adjusts DLL search paths. FFmpeg is an external program and
    # must use its own libraries rather than Python's bundled libraries.
    if os.name == 'nt' and getattr(sys, 'frozen', False):
        import ctypes
        ctypes.windll.kernel32.SetDllDirectoryW(None)
    return selected


def self_test():
    print('Dnkey Radio desktop runtime diagnostic', flush=True)
    print('Python:', sys.version.split()[0], flush=True)
    try:
        import discord
        import davey
        import nacl.bindings
        for name in ('discord.py', 'davey', 'PyNaCl'):
            print(f'{name}: {importlib.metadata.version(name)}', flush=True)
        print('DAVE protocol:', davey.DAVE_PROTOCOL_VERSION, flush=True)
        # Force actual native-library use, not merely an import.
        encoder = discord.opus.Encoder()
        encoded = encoder.encode(bytes(3840), 960)
        if not encoded:
            raise RuntimeError('Opus encoder returned no bytes')
        print('Opus encode: PASS', flush=True)
        key = bytes(nacl.bindings.crypto_secretbox_KEYBYTES)
        nonce = bytes(nacl.bindings.crypto_secretbox_NONCEBYTES)
        data = nacl.bindings.crypto_secretbox(b'test', nonce, key)
        assert nacl.bindings.crypto_secretbox_open(data, nonce, key) == b'test'
        print('PyNaCl native encryption: PASS', flush=True)
        # Verify the extracted core was actually bundled in the frozen worker.
        from audio_engine import CrossfadeAudioEngine
        if CrossfadeAudioEngine._mix_pcm(bytes(3840), bytes(3840), 0.5) != bytes(3840):
            raise RuntimeError('Audio engine PCM self-test failed')
        print('Audio engine PCM: PASS', flush=True)
        from voice_manager import VoiceManager, wait_for_voice_audio
        if not callable(VoiceManager) or not callable(wait_for_voice_audio):
            raise RuntimeError('Voice manager import self-test failed')
        print('Voice manager import: PASS', flush=True)
        from playback_controller import PlaybackController, PlaybackSnapshot
        if not callable(PlaybackController) or not callable(PlaybackSnapshot):
            raise RuntimeError('Playback controller import self-test failed')
        print('Playback controller import: PASS', flush=True)
        bundled = prepare_audio_path()
        if getattr(sys, 'frozen', False) and bundled is None:
            raise RuntimeError('Bundled FFmpeg/FFprobe were not found. Extract the whole release ZIP.')
        for exe in ('ffmpeg', 'ffprobe'):
            path = str(bundled / (exe + '.exe')) if bundled else shutil.which(exe)
            if not path:
                raise RuntimeError(f'{exe} is missing. Place both executables in FFmpeg/bin.')
            result = subprocess.run([path, '-version'], capture_output=True, text=True,
                                    timeout=15, check=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            print(result.stdout.splitlines()[0], flush=True)
        print('Local checks passed. Live Discord voice negotiation still requires testing.', flush=True)
        return 0
    except Exception as error:
        print(f'Diagnostic failed: {type(error).__name__}: {error}', flush=True)
        return 12


def main():
    if sys.stdout is not None:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace', line_buffering=True)
    if sys.stderr is not None:
        sys.stderr.reconfigure(encoding='utf-8', errors='replace', line_buffering=True)
    parser = argparse.ArgumentParser()
    parser.add_argument('--self-test', action='store_true')
    parser.add_argument('--supervised', action='store_true')
    args = parser.parse_args()
    # Keep the Windows Opus DLL discoverable during native import/initialization.
    result = self_test()
    if result or args.self_test:
        return result
    stop = threading.Event()
    if args.supervised:
        def listen():
            try:
                for line in sys.stdin:
                    if line.strip().lower() == 'stop':
                        break
            finally:
                stop.set()  # EOF also stops an orphaned worker.
        threading.Thread(target=listen, daemon=True).start()
    try:
        from bot import main as bot_main
        return bot_main(stop)
    except SystemExit as error:
        return int(error.code or 0)
    except Exception:
        import traceback
        traceback.print_exc()
        return 1


if __name__ == '__main__':
    sys.exit(main())
