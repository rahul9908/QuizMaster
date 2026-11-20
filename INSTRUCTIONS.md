# The Quizmaster — Instructions

## Overview

**The Quizmaster** is provided as a local HTML file named `The-Quizmaster.html`. These instructions cover how to open and run the file on a Windows computer.

> **Note:** This guide has not been verified against the HTML source. Upload `The-Quizmaster.html` to create accurate instructions for the quiz's questions, controls, rules, and scoring.

## 1. Open The Quizmaster

1. Open **File Explorer** on Windows.
2. Navigate to **Downloads**.
3. Find **`The-Quizmaster.html`**.
4. Double-click it to open in your default web browser, such as Chrome or Edge.

You can also press **Ctrl + O** in a browser and select the HTML file.

## 2. Use the Page

Once the page loads, follow the on-screen prompts and controls. If it contains a quiz, read the displayed instructions before answering questions. The exact buttons, navigation, timing, and scoring depend on the HTML implementation.

## 3. Troubleshooting

- **Page doesn't open:** Right-click the file, choose **Open with**, and select Chrome or Edge.
- **Page looks incomplete:** Make sure any accompanying asset files or folders have remained alongside the HTML file.
- **Interactive features don't work:** Open the browser developer console with **F12** and check for errors. Some web features may require running through a local web server rather than the `file://` protocol.
- **Changes aren't showing:** Save the HTML file, then reload the browser with **Ctrl + R**.

## 4. Optional: Run Through a Local Server

If you have Python installed, open a terminal in the folder containing the HTML file and run:

```bash
python -m http.server 8000
```

Then visit:

```text
http://localhost:8000/The-Quizmaster.html
```

Stop the server using **Ctrl + C**.

## 5. App-Specific Details to Document

After the HTML source is available, this guide can be expanded to include:

- Starting and restarting the quiz
- Choosing answers and submitting responses
- Moving between questions
- Any timer, hints, or difficulty settings
- How scoring, results, and progress work
- Any controls or keyboard shortcuts

