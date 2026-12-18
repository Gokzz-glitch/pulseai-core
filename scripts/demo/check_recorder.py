"""Exercise the same Chromium recorder used for the public-strip demo."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import sync_playwright
from replay_gateway import session  # Verify gateway imports without starting a session.


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv("PW_CHROMIUM_PATH") or None)
        try:
            context = browser.new_context(offline=True, record_video_dir=tmp,
                                          record_video_size={"width": 1440, "height": 900})
            try:
                page = context.new_page()
                page.set_content("<title>Recorder check</title><p>Local fixture</p>")
                page.wait_for_timeout(300)
                video = page.video
            finally:
                context.close()
            if video is None:
                raise RuntimeError("No recording produced")
            with Path(video.path()).open("rb") as stream:
                if stream.read(4) != bytes.fromhex("1a45dfa3"):
                    raise RuntimeError("Invalid WebM container")
        finally:
            browser.close()


if __name__ == "__main__":
    main()
