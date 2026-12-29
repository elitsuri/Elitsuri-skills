---
name: error-message-actionability-review
description: Review the error messages a product shows to people before shipping a feature. Check that each says what happened, what to do next and how to get help, without blame, internal detail or a string that cannot be translated.
---

# Error Message Actionability Review

Use before shipping a feature that can fail, after a support complaint about a confusing error, and when a new failure mode is added. This reviews the copy people see. It does not review logging, alerting or the failure handling behind the message.

1. Collect the messages as the user sees them, each with its trigger: a wrong password, a declined payment, a timeout, a missing permission, a validation rule, a rate limit. A message reviewed without its trigger cannot be judged.
2. Check that each message answers three questions in order: what happened, what the person can do now, and where to get help if that does not work. "Something went wrong" answers none of them.
3. Check the voice: no blame ("you entered invalid data"), no shouting, no jokes on a failure that costs money or time, and no exclamation marks on an error. In most cases the product is reporting its own failure, and the message should own it.
4. Check for internal detail that leaks or confuses: stack traces, exception class names, SQL, hostnames and IPs, internal service names, HTTP status codes without an explanation, and correlation ids shown without telling the person to quote them to support.
5. Check the action: a retry is useful only when the failure is transient, so "try again later" on a permanent error wastes the person's time. If the fix is on their side, name the field and the rule; if it is on yours, say so and give the status page or the contact.
6. Check that every message carries a stable code for support, that the code is unique, and that one condition does not produce two different codes in two places. A support conversation without a code starts from zero.
7. Check the copy mechanics: length that fits the smallest real surface (a toast, a mobile banner), no concatenation that breaks translation, named rather than positional placeholders, and no sentence assembled from fragments that only works in one language.
8. Return `trigger | message | what happened | next action | code | finding`. Label each finding `confirmed`, `possible` or `not checked`. Propose the replacement copy for each finding instead of describing the problem.

## Worked checks

- "Error: TypeError: Cannot read properties of undefined (reading 'id')" reaches the user. It names an internal type, tells them nothing and leaks the stack shape. Replace it with what failed and what to do, and keep the type in the log next to a correlation id.
- "Invalid input. Please try again." on a permanent validation rule asks the person to repeat an action that cannot succeed. Name the field and the rule, and offer a retry only for transient failures.
- A payment failure says "Your card was declined" with no next step. Add what the person controls (another card, contact the issuer) and keep the code so support can see which decline it was.
- Two screens report the same failure with codes `E4021` and `PAYMENT_FAILED_2`. Support cannot search one condition across both, so consolidate the codes before release.
