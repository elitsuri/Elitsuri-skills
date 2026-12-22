# Review cases

## C1. Base fits; review is the risk

In [capacity.json](capacity.json), builder capacity is 420 minutes, reviewer capacity is 240. High loads are 420 and 300. Expected: `fits base only`, with a 60-minute review shortfall at high estimate. Confirm another 60 reviewer minutes or move the deadline; do not add developer hours and call the review solved.

## C2. Work arrives after the reviewer is gone

The reviewer has four free hours Monday; the build finishes Tuesday. The deadline is Wednesday, and the reviewer has no free slots after Monday. Expected: ordering fails despite unused weekly headroom. Do not recommend promising Wednesday. Reassign review, move the build, or request a later deadline. Set `ordering_verified` false in the optional checker.

## C3. Two roles, one contractor

One contractor has eight free hours and appears under both Builder and Reviewer. Each role has a five-hour task in the same window. Expected: one ten-hour load on an eight-hour person. Combine rows into the same bucket and report two hours short, or leave capacity unverified if their availability is unknown.
