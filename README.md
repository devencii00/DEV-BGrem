# devrembg

<p align="center">
  <img src="assets/devrembg.png" alt="devrembg logo" width="128">
</p>

**devrembg** is a desktop-friendly, CPU-based image background remover. It runs a small web interface on your own computer and uses the `rembg` and ONNX Runtime projects to process images locally.

## Features

- Process JPG, PNG, and WebP images (up to 120 MB per image).
- Choose between the faster `u2netp` model and the more accurate `u2net` model.
- Optionally enable alpha matting to improve fine edges such as hair and fur. This takes longer, especially on large images.
- Preview results and export transparent images as lossless PNG, WebP, or a resized PNG.
- Keep your images on your computer: the server listens only on `127.0.0.1`.

## Requirements

- Windows
- Python 3.10–3.12 is recommended for compatibility with `rembg` and ONNX Runtime.
- An internet connection for the initial dependency and model downloads. After setup and model downloads, image processing works offline.

## Quick start

1. Install Python if it is not already installed. During installation, enable **Add Python to PATH**.
2. Keep `devrem_launcher.pyw`, `devrembg.py`, and `ui.html` together in the same folder.
3. Double-click `devrem_launcher.pyw`. On first launch, it installs missing Python packages and downloads the AI models. This can take a while; the models total approximately 180 MB.
4. When the launcher reports that the server is running, open **http://127.0.0.1:5858** in your browser. The launcher normally opens it automatically.
5. Choose an image, select a model and options, then select **Remove background**. Choose an export preset and save the result.

The launcher can be closed to the system tray while the server is running. Use its tray menu or launcher window to stop the server or exit.

## Run without the launcher

From the application folder, install the server dependencies and start the app:

```powershell
python -m pip install flask rembg onnxruntime pillow
python devrembg.py
```

The server opens the browser automatically. To download and prepare both models before opening the interface:

```powershell
python devrembg.py --prefetch
```

To use the launcher, install `pystray` as well:

```powershell
python -m pip install pystray
```

## Export presets

| Preset | Output |
| --- | --- |
| Original | Full-resolution, lossless PNG |
| High | Full-resolution WebP at 90% quality, with transparency |
| Medium | PNG fitted within 1280 × 1280 pixels; images are not enlarged |

The browser preview is downscaled for display; exports use the full-resolution result except for the Medium preset.

## Local files and privacy

- AI models are stored in the `models/` folder beside the application and are downloaded on first use if they are missing.
- Launcher settings, including the selected theme and last-used save folder, are stored in `config.json` beside the application.
- Temporary image-processing files are kept in a uniquely named folder under the operating system's temporary directory and removed when the server exits. The server keeps up to six finished jobs during a run.
- Images are sent only to the local server on your computer. Model and package downloads require internet access during setup; image processing does not upload images.

Keep the launcher and server files together. Do not share `config.json` if you do not want to share your last-used save path.

## Troubleshooting

- **Setup or model download fails:** Check your internet connection, confirm that Python 3.10–3.12 is selected, then start the launcher again.
- **The page does not open:** Confirm that the launcher says the server is running, then open `http://127.0.0.1:5858` manually. If that port is already in use, stop the other application using it.
- **Processing is slow:** Background removal runs on the CPU. Try the Fast (`u2netp`) model and leave Edge smoothing disabled.
- **A model is unavailable:** Start the launcher with internet access, or run `python devrembg.py --prefetch` from the application folder.

Only process images you own or have permission to edit.
