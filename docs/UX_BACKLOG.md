# Audio Transcriber UX suggestions

Feedback on 0.7.3, December 13, 2026. All four suggestions were implemented
in 0.7.4. See the [user guide](USER_GUIDE.md) for the current controls.

## Live dictation window

Give **Live dictation** roughly the same default size as the main lecture
window. Fit the controls without vertical scrolling at typical display sizes.
On smaller screens, scrolling over a setting should keep moving the window
contents. A user reported accidentally changing settings when the pointer
passed over a control while scrolling.

## Pop-out text view

Add a **Pop out** button for the active text tab, including **Original**,
**Words**, **Edited**, **Transcript**, **Notes**, and **Summary**. Let users
resize the text window independently so they can read comfortably while
keeping the main window small.

## Manual retry when changing modes

Switching between **Lecture** and **Dictation** should change the selected
mode without rerunning work or replacing existing results. Put **Redo** next
to **Pause** so the user can explicitly retry with the selected mode.

## Import from link

When direct import fails and browser playback is needed, explain why the app
is asking to open a browser, which recording to play, and when it is safe to
close the window. Use the selected browser's name in the prompt.

> We couldn't import audio directly from this link. Open the page in Google Chrome?
>
> Sign in if asked, then press **Play** on the recording you want to transcribe.
> Leave the browser window open until the download finishes.
>
> The app's browser profile remembers your sign-in.

Once the browser opens, keep the next step visible in Audio Transcriber.

> When the recording appears below, select it and click **Download and import**.
