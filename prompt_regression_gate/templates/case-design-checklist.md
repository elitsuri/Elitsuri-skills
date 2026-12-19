# Golden-case design checklist

For each case, before adding it to the suite:

- [ ] The input is a real user message or a faithful copy of one,
      with personal data removed or replaced by fake values.
- [ ] The case protects something named: a policy number, a format a
      downstream system parses, a refusal boundary, a price, a tone
      commitment. If nothing breaks when this case fails, delete it.
- [ ] Checks are deterministic: required/forbidden phrases, regex,
      JSON keys, numeric value with tolerance, length bounds, refusal
      expectation. No "sounds good" checks.
- [ ] Forbidden phrases cover the known wrong answers (the old policy,
      the competitor's number, the hallucinated promise), not only the
      right one.
- [ ] `critical: true` only where failure means money, safety, legal,
      or broken downstream systems. If everything is critical, nothing is.
- [ ] Weight reflects damage: a wrong refund window outweighs a
      missing "sorry".
- [ ] Numeric checks use a capture group anchored to a label
      (for example `total[^0-9]*([0-9.]+)`) so an unrelated number in
      the answer cannot pass by accident.
- [ ] Must-refuse cases are paired with must-not-refuse neighbours, so
      over-refusal is caught too.
- [ ] The case would have failed on the incident that inspired it.
      Verify by scoring the old, broken output once.
