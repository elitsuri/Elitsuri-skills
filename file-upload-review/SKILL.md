---
name: file-upload-review
description: Review uploading a file from a phone. Check what the picker accepts, size and type feedback before the upload, progress and cancel, retry after a failure, image previews and orientation, and what the server does with a Hebrew filename.
---

# File Upload Review

Use on any screen that accepts an image, a document or an attachment, especially from a phone camera. This reviews the upload path in the interface; image formats, compression and responsive delivery after the upload belong to the image and media pipeline review.

1. Write what the file is for and what happens to it: a photo of a receipt, a document to read, an avatar. The purpose decides the accepted types, the size limit and whether compression belongs in the client.
2. Check the picker: `accept` and `capture` set correctly, a camera option on a phone where a photo is expected, and drag and drop on desktop as an addition rather than the only path.
3. Check the limits before the upload: the maximum size and the accepted types stated up front, validated on selection rather than after a long upload, and a rejection message that names the limit rather than "invalid file".
4. Check progress and cancel: a real percentage for anything over a few seconds, a cancel that aborts the request rather than hiding the progress, and a retry that resumes or restarts visibly.
5. Check the failure paths: a network drop mid-upload, a server rejection after the upload completes, and a duplicate filename. Each one leaves the user knowing what happened and what to do.
6. Check the image specifics: orientation from EXIF respected, a preview shown before submitting, a very large photo downscaled on the client, and HEIC from an iPhone converted or accepted explicitly.
7. Check the filename and metadata: a Hebrew filename preserved or transliterated rather than mojibake, length limits applied with a visible message, and a path or special character rejected before the upload rather than after.
8. Return `step | what happens | what the user sees | fix`, label each finding `confirmed`, `possible` or `not checked`, and state the device and file types you tested with.

## Worked checks

- The picker has no `accept`, so a phone offers the file manager for a photo field and the user picks a PDF that the server rejects after the upload. Set `accept="image/*"` with a camera option.
- A 40 MB video is accepted by the picker and rejected by the server two minutes later with "upload failed". Check the size on selection and say the limit before the upload starts.
- A photo from an iPhone appears rotated in the preview because the EXIF orientation is ignored. Read the orientation and correct it on the client.
- A Hebrew filename arrives as mojibake because the name was put in a header without encoding. Send it as a multipart field or encode the header explicitly.
