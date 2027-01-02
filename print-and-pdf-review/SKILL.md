---
name: print-and-pdf-review
description: Review what a dashboard looks like when it is printed or saved as PDF. Check backgrounds and colors, page breaks inside cards, the Hebrew right-to-left flow, headers and footers, and links that only exist on screen.
---

# Print and PDF Review

Use when people print a report, save a page as PDF or send a document to a client. This reviews the printed or PDF page; exporting structured data as a file is the data export review.

1. Ask what the printed artifact is for: an internal printout, a client deliverable, an archive. That decides whether it needs a header with a date, a title, and a page number.
2. Print the screen to PDF and read it: does it look like the screen, or like a stripped page with white boxes where the cards were.
3. Check backgrounds and colors: dark themes print as white with light text invisible unless `print-color-adjust` is set, and a colored status chip that carries meaning prints as an empty box.
4. Check page breaks: a card or a table row split across two pages, a heading stranded at the bottom of a page, and a table header that does not repeat on the second page.
5. Check the layout under print: fixed and sticky chrome that prints on every page, a sidebar that consumes a third of the width, and a scroll container that prints only its first screen of content.
6. Check the Hebrew and RTL flow: page margins and headers mirror correctly, mixed Hebrew and Latin text does not reorder, and page numbers and dates are placed on the side the reader expects.
7. Check what is screen-only: buttons, navigation, filters, tooltips, expand controls and anything that needs a click must be hidden or replaced with the information it revealed.
8. Return `element | on screen | in print | fix`, label each finding `confirmed`, `possible` or `not checked`, and attach the printed PDF rather than describing it.

## Worked checks

- The dark dashboard prints as a white page with invisible light-grey labels, so the PDF a client receives is unreadable. Add a print stylesheet with dark text on white.
- A live status chip prints as an empty rounded box because the color is a background and the print setting strips it. Print the status as text with a border.
- A long table breaks mid-row across pages and the header appears only on the first page, so the second page is a grid of numbers with no columns. Repeat the header and avoid breaking rows.
- The fixed bottom navigation prints on every page, covering the last rows of content each time. Hide fixed chrome in print.
