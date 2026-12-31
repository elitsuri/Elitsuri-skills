---
name: deploy-freeze-change-window-check
description: Review a change freeze or a deploy window before it is enforced. Check which systems and teams it covers, how an emergency gets through, what else is scheduled in the same hours, and who is watching.
---

# Deploy Freeze and Change Window Check

Use before announcing a freeze, before a high-traffic period, and when a change slipped through a window. This reviews the window. It does not approve individual changes.

1. Write down the window: start, end, timezone, which systems it covers, and which kinds of change it blocks (schema, configuration, infrastructure, dependency). A freeze that covers only application deploys leaves migrations running.
2. Check who is covered: every team that deploys to the affected systems, including the data team, the mobile release train that ships through a store, and any vendor with access. A freeze one team never heard of is a suggestion.
3. Check the exemptions and how they are granted: a documented emergency path with an approver, a defined severity that qualifies, and a record of every exemption used. An exemption granted in a chat is an undocumented deploy.
4. Check collisions: another team's migration, a certificate renewal, a vendor's maintenance window, a marketing launch in the same hours. The freeze protects the system from your changes, not from everyone's.
5. Check the notice: how far ahead the window is announced, where, and to whom. A freeze announced the day before is a surprise that gets ignored.
6. Check who is watching during the window: the person, the dashboards, and whether the on-call knows the freeze is active. A freeze with no watcher is a quiet period with no protection.
7. Check the exit: what has to be true to end the freeze, who declares it, and how queued changes are released without a stampede in the first minute.
8. Return `window | covered systems and teams | exemptions | collisions | notice | watcher | exit | finding`. Label each finding `confirmed`, `possible` or `not checked`. Do not approve an exemption as part of the review.

## Worked checks

- The freeze covers application deploys from Friday noon and the data team's migration runs Friday at 14:00, because the database was not in the covered list.
- The freeze is announced in the platform channel, and the mobile team ships to the store that week with a server-side flag change nobody mentioned.
- An exemption is granted in a direct message to unblock a fix, the fix ships, and nothing records who approved it or which severity qualified.
- The freeze ends at midnight and eleven teams deploy in the first ten minutes, which is a coordinated outage the freeze itself caused.
