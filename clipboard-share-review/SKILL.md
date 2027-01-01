---
name: clipboard-share-review
description: Review copying and sharing from a product. Check what the copy button actually puts on the clipboard, the native share path on a phone, and what a shared link looks like when it lands in a chat.
---

# Clipboard and Share Review

Use on any screen with a copy button, an invite link, a share action or a link people send to each other. This reviews the value or link that leaves the product through a copy or share control; the words of a message a person sends to someone else are the messaging review.

1. List every copy and share control: an id, a link, a code, a summary, an invite, and the share sheet on a phone. Note exactly what each one puts on the clipboard or into the share target.
2. Check the copied value: the raw value with no decoration, no label, no surrounding quotes, and no leading or trailing whitespace. A copied id with a trailing space fails validation somewhere else and looks like the user's mistake.
3. Check what is visible around the copy: the value shown must be the value copied, and a masked or truncated display must copy the full value rather than the mask.
4. Check the feedback: a short confirmation next to the control, the failure reported rather than swallowed, and the clipboard write attempted on a user gesture.
5. Check the share path on a phone: `navigator.share` where it exists, a copy-link fallback where it does not, and the same content either way. The share sheet must not offer an option that sends a link without a preview.
6. Check the link that gets shared: absolute, canonical, no tracking parameters added by the client, and it opens the same view for someone without a session. A share link that requires the sender's local state is not a link.
7. Check the link preview: a title, a description and an image that render when the URL lands in a chat, and a title that names the object rather than the product. A bare URL in a chat is a wasted share.
8. Return `control | what it copies or shares | problem | fix`, label each finding `confirmed`, `possible` or `not checked`, and paste the result into a plain text editor and a chat before calling it correct.

## Worked checks

- The copy button copies the formatted display value with a thousands separator, so pasting an amount into a bank field fails. Copy the raw value and keep the formatting for the screen.
- A masked identifier is shown as 1234-**** and the copy button copies the mask, so the user pastes a masked value everywhere. Copy the full value while the display stays masked.
- The share link contains the sender's session token in the query string, so forwarding the link hands over an account. Use a server-issued, expiring share token instead.
- The invite link opens a blank screen for a recipient without a session because the view needs the sender's loaded store. Route the recipient to a public join page with the invite code.
