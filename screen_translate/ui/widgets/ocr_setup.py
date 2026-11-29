"""Platform-specific setup instructions shared by OCR settings and onboarding."""

from __future__ import annotations

import sys


def tesseract_setup_text() -> str:
    """Return manual setup instructions for the current desktop platform."""
    if sys.platform == "win32":
        install = (
            "Install Tesseract manually via winget:\n"
            "  winget install UB-Mannheim.TesseractOCR\n"
            "Or download the installer from:\n"
            "  https://github.com/UB-Mannheim/tesseract/wiki\n"
            "If it is not on PATH, browse to tesseract.exe below "
            "(usually C:\\Program Files\\Tesseract-OCR\\tesseract.exe)."
        )
    elif sys.platform == "darwin":
        install = (
            "Install Tesseract and language packs manually via Homebrew:\n"
            "  brew install tesseract tesseract-lang"
        )
    else:
        install = (
            "Install Tesseract and language packs manually using your package manager:\n"
            "• Debian / Ubuntu: sudo apt install tesseract-ocr tesseract-ocr-all\n"
            "• Fedora: sudo dnf install tesseract tesseract-langpack-eng\n"
            "• Arch: sudo pacman -S tesseract tesseract-data-eng"
        )
    return install + "\n\nRefresh OCR status after installing manually, or use Download language pack above for extra languages."
