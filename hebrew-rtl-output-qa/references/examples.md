# Hebrew RTL examples and review cases

These examples use fictional data.

## Chat fallback

> ההזמנה נקלטה. זה מספר האסמכתה:
>
> `INV-2026-0042`
>
> הסכום לזיכוי: 120.50 ש״ח.
>
> קישור למעקב:
>
> https://example.com/track/INV-2026-0042

Describe a credit in words rather than adding a sign unless the exact signed value is required. If the signed value is required, keep `-120.50` intact and place it on its own line if needed.

## HTML excerpt

```html
<section lang="he" dir="rtl">
  <p>מספר האסמכתה: <bdi dir="ltr">INV-2026-0042</bdi>.</p>
  <p>סכום הזיכוי בש״ח: <bdi dir="ltr">-120.50</bdi>.</p>
  <p>שם לתצוגה: <bdi>North Studio</bdi>.</p>
</section>
```

Treat names as plain text when inserting them. The sample is a display excerpt, not a sanitizer.

| Input | Expected check |
| --- | --- |
| Hebrew prose with `INV-2026-0042` and parentheses | Parentheses enclose the intended phrase; pasted ID matches exactly. |
| Hebrew prose with `-120.50` or `+3.4%` | Sign stays attached to the value visually and in copied text. |
| A long LTR URL on a small screen | It remains selectable and unchanged; no punctuation becomes part of the URL. |
| An app shows a different order than the browser preview | Classify the browser as checked and the app as a separate failure or unknown. |

Further reading: [W3C guidance on inline bidirectional markup](https://www.w3.org/International/articles/inline-bidi-markup/).
