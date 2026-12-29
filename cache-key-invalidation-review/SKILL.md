---
name: cache-key-invalidation-review
description: Review how a response or object is cached before it leaks between people or serves stale data. Check the key, the TTL, the Vary dimensions, personalization, and every place the value has to be invalidated.
---

# Cache Key and Invalidation Review

Use before adding a cache, after a report of one person seeing another's data, and when a page serves something that changed hours ago. This reviews one cached resource across the layers it passes through. It does not tune the cache server.

1. List every layer between the origin and the person: browser, service worker, CDN, reverse proxy, application cache, query cache and the object store's own metadata. Each has its own key and TTL, and a fix at one layer does nothing for the others.
2. Write the cache key out exactly: the URL with its query parameters, the method, the host, and anything the application adds. A key that omits a parameter the response depends on serves one request's answer to another.
3. Check for personalization in a shared cache: a response that varies by session, user, tenant, permission or locale needs that dimension in the key or a `private` or `no-store` directive. A cached page showing another person's name is a data leak, not a performance bug.
4. Check `Vary` for content negotiation: `Accept-Language`, `Accept-Encoding`, and any custom header the response reads. A CDN that ignores `Accept-Language` serves the wrong language to everyone who arrives after the first request.
5. Check the TTL against how stale the data may be, not against the speed target: a price, a stock count, a permission list and a public article have different tolerances. An infinite TTL on mutable data is a bug waiting for the first update.
6. Check invalidation on write: which entries a create, update or delete has to purge, whether the purge is by exact key or by tag, and whether it happens before or after the write commits. A purge before the commit repopulates the stale value.
7. Check the failure modes: a stampede on expiry, a stale-while-revalidate window nobody measured, a purge that fails silently, and a fallback that serves stale content without a header saying so.
8. Return `layer | key | TTL | Vary | personalization | invalidation trigger | finding`. Label each finding `confirmed`, `possible` or `not checked`. Do not flush a production cache to test it.

## Worked checks

- A product page is cached at the CDN by URL only and includes a "your cart" badge rendered server-side. The first visitor's cart is served to everyone for the next hour. The dimension is missing from the key, and the fix is to render the badge client-side or mark the response private.
- `Vary: Accept-Encoding` is set and `Accept-Language` is not, while the page is translated on the server. Every visitor after the first receives the first visitor's language.
- The key uses the path but not the `?page=` parameter, so page two of a list returns page one from cache. The parameter is part of the response and has to be part of the key.
- An update purges the cache before the transaction commits, a concurrent read repopulates the old value, and the purge looks successful. Purge after the commit, or version the key.
