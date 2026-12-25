# Licences of what we ship

Our own code is proprietary (`LICENSE`). It uses other people's open-source software, and each part keeps its own licence. This
page says what those licences ask of us and which check watches it. It is an engineering record, not legal advice.

| Part | Licences | What we do |
|---|---|---|
| Code, fonts and recordings that the dashboard sends to a browser | MIT, ISC, BSD, Apache-2.0; fonts OFL-1.1; recordings from PhysioNet/CinC 2017 ODC-By 1.0 | Their texts and credits must travel with them. They are in `/licences.txt`, linked at the bottom of the page |
| Python packages of the backend | MIT, BSD, Apache-2.0, PSF-2.0; `certifi` MPL-2.0; `paho-mqtt` EPL-2.0 or BSD-3-Clause, we choose the second | We change none of their files. All but `pyserial` have their text in the image |
| Libraries inside those packages (`numpy`, `scipy`, `google-crc32c`) | BSD; GCC's Fortran library GPL-3.0 with the exception for compiled programs; `libquadmath` LGPL-2.1 | They are separate files that can be replaced |
| Caddy, Prometheus and Alertmanager with nearly 300 Go libraries, compiled by us | Apache-2.0, MIT, BSD, ISC, CC0; nine libraries MPL-2.0, unchanged | The texts of all of them are in the two images, `/usr/share/licenses` |
| Web pages of Prometheus and Alertmanager, unchanged from their makers | Lists by their makers | Inside the programs. The old Alertmanager page brings no list of its own |
| Eclipse Mosquitto, unchanged from its maker | EPL-2.0 or BSD-3-Clause, we choose the second | Texts in the image, `/usr/share/licenses/mosquitto` |
| nginx, unchanged from its maker | BSD-2-Clause | Text in the image, `/usr/share/licenses/nginx` |
| Debian and Alpine system packages | many are GPL or LGPL, such as the shell and the C library | They run next to our code and are not part of it |
| Firmware of the ESP32 board | Arduino core LGPL-2.1, PubSubClient MIT; parts inside the core not reviewed | See below |
| Databases used to measure the screen (MIT-BIH, CinC 2017) | ODC-By 1.0 | Named with every result. Except for the recordings in the first row they are not in the repository |

## Before something is given to somebody else

Running the stack on our own server gives away only what a browser loads. Handing over an image (a clinic that runs it
itself, a public registry) or a **board with the firmware on it** is distribution, and asks for more. Neither is ready:

- **Images.** The texts of all parts have to come along, and the GPL and LGPL parts need their source code or an offer
  of it. The four Alpine images have no texts of their system packages.
- **Boards.** The Arduino core is linked into our firmware. Its LGPL-2.1 then asks for the licence text and a notice with
  the device, the source of the core, and a way to put a changed core into our firmware, for example our object files. The parts
  inside the core (Wi-Fi, TLS, the operating system) have licences of their own that nobody here has read yet.

Have a lawyer look before the first such delivery.

## The checks

- `scripts/licence_report.py`, called by `scripts/scan_images.sh` on the five images: fails on a licence that is not on its
  list, on a package or Go library without a readable licence, on an unknown library inside a Python package, and on an
  exception that is no longer needed. It writes the full list to `out/sbom/<image>.licences.txt`. It cannot see code that a maker
  compiled into his own Python package, such as the Rust libraries in `cryptography` and `pydantic-core`.
- `licences.sh` in the builds of `deploy/caddy` and `deploy/monitoring`: collects the texts of the Go libraries that are
  really compiled in, and stops the build when one has none.
- `npm run notices -- --check` in `frontend/`: fails when the build sends something to the browser whose licence text is
  not in `/licences.txt`, or when that file is out of date. After an update, `npm run notices` writes it again.
- `scripts/compose_smoke.py`: the running dashboard serves the texts.

When one of them stops an update: read the new package's licence first, then add it to the list with a reason or take the
package out.
