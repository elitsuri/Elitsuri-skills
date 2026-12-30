---
name: transactional-email-render-check
description: Review a transactional or notification email before it is sent to real recipients. Check the subject, the plain-text part, every link, the images, the personalization and the compliance lines in the clients people use.
---

# Transactional Email Render Check

Use before a template change ships, after a redesign, and when a customer forwards a broken message. This checks one message as it renders. It does not review deliverability, authentication records or the send infrastructure.

1. Render the message in the clients that matter: a desktop client, a mobile client, a webmail with images blocked, and a plain-text reader. Looking right in one client is not a check.
2. Check the subject and preheader: a length that survives truncation on a phone, no unfilled placeholder, and a preheader that adds information rather than repeating the subject.
3. Check the plain-text alternative: it exists, it carries the same link and the same code, and it is not the HTML stripped into an unreadable run.
4. Check every link: the domain matches the sending domain or a known tracking domain, the link resolves, the unsubscribe works, and nothing points at a staging host. A link to localhost in a production email is a support ticket with a screenshot.
5. Check the images: alt text on every image, a message that still makes sense with images blocked, and no offer that exists only inside an image.
6. Check personalization: a missing first name, the fallback when the field is empty, a right-to-left name inside a left-to-right layout, and a currency or date in the recipient's format.
7. Check the compliance parts: an unsubscribe or preference link on anything marketing, a physical address where the law requires one, and a line saying why the person is receiving the message.
8. Return `element | rendered result | client | finding | fix`. Label each finding `confirmed`, `possible` or `not checked`. Do not send a test to a real customer list.

## Worked checks

- The HTML part renders and the plain-text part is missing. Clients that prefer text, and people who read text, get an empty message.
- A password reset link points at `http://localhost:3000/reset?token=...` because the template uses the development base URL. Every reset in production fails, and the token travels over plain HTTP.
- The first-name placeholder renders as `Hi ,` for a customer with no name on file. The fallback is missing, and the empty space is where the personalization was meant to be.
- The whole message is a single image with the offer inside it. With images blocked, the default in several clients, the recipient sees an empty box and no text alternative.
