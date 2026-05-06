# Python PTP Camera Script (python-gphoto2)

This project provides a small Linux CLI utility to talk to PTP cameras using `python-gphoto2`.

## 1) Install system dependencies (Linux)

On Debian/Ubuntu:

```bash
sudo apt update
sudo apt install -y gphoto2 libgphoto2-dev python3-dev
```

## 2) Create virtual environment and install Python deps

```bash
sudo  apt install python3.10-venv
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

## 3) Check that camera is detected

Connect camera over USB (in PTP/MTP mode if required), then run:

```bash
python ptp_camera.py summary
```

## 4) Useful commands

Show camera details:

```bash
python ptp_camera.py summary
python ptp_camera.py about
python ptp_camera.py manual
```

List files from camera storage:

```bash
python ptp_camera.py list-files
python ptp_camera.py list-files --limit 25
```

Capture and download an image:

```bash
python ptp_camera.py capture
python ptp_camera.py capture --out ./my_captures
```

Start/stop video recording:

```bash
python ptp_camera.py start-recording
python ptp_camera.py stop-recording
python ptp_camera.py record --seconds 8
```

Find record-related camera config keys (useful per camera model):

```bash
python ptp_camera.py find-config record
python ptp_camera.py find-config movie
```

## Sony RX100M7 Notes

- Put the camera in Movie mode before trying start/stop recording.
- On Sony cameras, recording control is usually exposed as `movie` (sometimes `moviecapture`).
- `about` and `manual` may return "Unsupported operation" depending on camera firmware/driver support.
- If start/stop fails, run `find-config` and share the output so the script can be tuned to your exact firmware behavior.
- If output looks like a static frame in an `.mp4`, use `record --seconds 8` and check the reported `Movie Recording State` transitions.
- If the camera is not detected reliably, check USB connection mode settings on camera and disable other apps that may auto-connect.

## Troubleshooting

- If no camera is found, close apps that might hold the device (photo import tools, desktop automount viewers).
- If permissions fail, test with `gphoto2 --auto-detect` first and consider adding udev rules for your camera vendor/product.
- Some cameras need to be unlocked or switched to a remote/control mode.

### Error: Could not claim the USB device (-53)

This means another process grabbed the camera before gphoto2.

Run these steps on Linux:

```bash
gphoto2 --auto-detect
gio mount -l | grep -i gphoto || true
gio mount -u "gphoto2://Sony_DSC-RX100M7_C7EDD06D47D7/" || true
pkill -f gvfsd-gphoto2 || true
pkill -f gvfs-gphoto2-volume-monitor || true
```

If you still see a gphoto2 mount in `gio mount -l`, unmount each listed `gphoto2://...` URI with `gio mount -u`.

Then unplug/replug camera and retry:

```bash
python ptp_camera.py summary
```

If it still fails, test once with sudo to confirm it is a permissions/ownership issue:

```bash
sudo -E .venv/bin/python ptp_camera.py summary
```

If sudo works but normal user does not, add a udev rule for your Sony USB vendor/product IDs.

If you are connected over SSH and `systemctl --user` complains about DBus variables, do not use `sudo systemctl --user ...`; run `gio mount -u` and `pkill` as your normal user in the same session that owns the GVFS mount.
