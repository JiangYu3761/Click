#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SWIFT = ROOT / "Probe" / "NativeSentenceReader" / "SentenceReaderNative.swift"

MARKERS = [
    "readerTitlebarAccessory.layoutAttribute = .right",
    "window.addTitlebarAccessoryViewController(readerTitlebarAccessory)",
    "window.removeTitlebarAccessoryViewController(at: index)",
    "setReaderChromeVisible(false)",
    "installReaderChromeMonitor",
    "titlebarAppearsTransparent",
    ".fullSizeContentView",
    "readerWebViewBottomConstraint!",
    'symbolName: "books.vertical.fill"',
    'symbolName: "list.bullet"',
    'symbolName: "textformat.size"',
    "notesRailWidthConstraint = notesRail.widthAnchor.constraint(equalToConstant: 0)",
    "notesRail.isHidden = true",
    "notesRail.bottomAnchor.constraint(equalTo: footer.topAnchor",
] + [
    f"{view}.topAnchor.constraint(equalTo: root.safeAreaLayoutGuide.topAnchor"
    for view in ["webView", "comicReader.webView", "pdfReader.view", "notesRail"]
]


def main() -> int:
    if not SWIFT.exists():
        print(f"immersive chrome static FAIL missing={SWIFT}")
        return 1
    text = SWIFT.read_text(encoding="utf-8")
    missing = [marker for marker in MARKERS if marker not in text]
    if missing:
        print(f"immersive chrome static FAIL missing_markers={missing}")
        return 1
    forbidden = [
        "readerHeaderView",
        "revealReaderChromeTemporarily",
        "scheduleReaderChromeAutoHide",
        "readerWebViewBottomConstraint?.constant = visible ? -80 : -4",
    ]
    present = [marker for marker in forbidden if marker in text]
    if present:
        print(f"immersive chrome static FAIL layout_reflow_markers={present}")
        return 1
    print("immersive chrome static PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
