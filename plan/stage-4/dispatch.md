# Exposure — Stage 4: revisions, late scans and accepted risk

The requirements of stages 1 to 3 continue to apply, with the changes below. Numbered
section references such as §3 and §9 refer to `stage-1.md`; named sections such as "Reading
the past" refer to `stage-3.md`.

This stage has six parts. The feed amends and withdraws advisories, and a new severity moves
fix-by days. The feed can learn late that an advisory has been exploited. A scan can arrive
late and change what the service knew about earlier days, and the operations team can read
what it knew about a day at an earlier time. A team can accept the risk of an exposure until
a day. And a team may fail to carry out an upgrade of a plan.

## Amendments and withdrawals

```
POST /advisories/{advisory_id}/amendments      feed
{"day": 12, "ranges": [{"introduced": "1.0.0", "fixed": "1.3.0"}], "severity": 85}
→ 200 {"advisory": {...}}

POST /advisories/{advisory_id}/withdrawal      feed
{"day": 14}
→ 200 {"advisory": {...}}
```

An amendment carries `day` and at least one of `ranges` and `severity`, each as in §7. From
then on, the advisory has the new values. A withdrawal carries `day` only. From then on, the
advisory exposes nothing. Both take an `Idempotency-Key` as in §12. Amending, withdrawing or flagging (§7) a withdrawn advisory
is `409 withdrawn`.

The advisory record shows its current `ranges` and `severity`, and always carries
`amended_day` (the day of its last amendment, or `null`) and `withdrawn_day` (or `null`).

## Exploits found late

```
POST /advisories/{advisory_id}/exploited      feed
{"day": 30, "since": 24}
→ 200 {"advisory": {..., "exploited_day": 24}}
```

A flag may carry `since`: the day from which the advisory has been exploited, an integer from
0 to the flag's `day`. Anything else is `422 validation_failed`. A `since` earlier than the
advisory's `published_day` is `409 before_publication`. The advisory's `exploited_day`
becomes `since`; without it, the flag's `day`, as in §7.

## Exposures over time

What a deployment runs and what an advisory covers can now change for earlier days, so §1
rule 2, §9 and rule 5 are restated by moment. Requests are ordered by `day`, and requests
with the same `day` by the order the service accepted them.

- A deployment runs, at a moment, what its last scan up to that moment reported.
- An advisory has, at a moment, the `ranges` and `severity` of its last amendment up to that
  moment, or those it was published with. It covers nothing before its publication or after
  its withdrawal.
- An exposure of a deployment to an advisory runs from the moment rule 2 starts to hold until
  the moment it stops. Its `opened_day` is the day of its first moment.

Rule 5 becomes: an exposure's `fix_by` is its `opened_day` plus the days §9 gives for the
advisory's `severity` on the day read: the highest accepted `day`, or `as_of`.

An open exposure is one that holds now. "Reading the past" shows each day as it is known
now, including what a late scan received afterwards says about it.

## Late scans

A scan's `day` may be up to 14 lower than the highest accepted `day`. Any lower is
`409 stale_time`. Every other request keeps §3's rule. A scan with a lower `day` than another
scan of the same deployment changes what that deployment runs only until the later scan.
`last_scan_day` is the highest `day` among the deployment's scans.

## Reading what was known

`GET /exposures` and `GET /summary` also accept `known` together with `as_of`: a day from
`as_of` up to the highest accepted `day`. Anything else, or `known` without `as_of`, is
`422 validation_failed`, checked after `as_of`. With `known`, the response shows day `as_of`
as the service knew it at the end of day `known`: as if the only requests made were those it
accepted before it first accepted a request with a `day` greater than `known`.

## Accepted risk

```
POST /acceptances       team (own deployments), ops
{"deployment_id": "d1", "advisory_id": "A1", "until": 40, "day": 12}
→ 201 {"acceptance": {"deployment_id": "d1", "advisory_id": "A1", "from": 12, "until": 40}}
```

`until` is a day, at least `day`. An unknown deployment, or another team's to a team, is
`404 not_found`. An advisory to which the deployment has no open exposure, including an
unknown one, is `409 not_exposed`. An acceptance is idempotent as in §12.

An exposure is **accepted** on a day when an acceptance of its deployment and advisory has
`from` at most that day and `until` at least that day. Every exposure record carries
`accepted_until`: the highest `until` among the acceptances covering the day read, or
`null`. On a day it is accepted, an exposure is not `overdue` and its weight (§11) is 0.
Rule 4 does not count an exposure accepted on the plan's day.

## Upgrades that fail

A team may fail to carry out an upgrade of a plan. The deployment then runs what it ran
before, and the scanner reports a change only when there is one (§8).

## Upgrades

`POST /_test/import` also accepts a document exported by the stage-3 service. Its advisories
were never amended or withdrawn, there are no acceptances, and the quarter continues from
where the export left it. A response completed before the export is repeated exactly as it
was. After such an import, a scan dated before the highest `day` the document records is
`409 stale_time`, and `known` must also be at least that day; earlier is
`422 validation_failed`.

## A starting policy

The policy of stage 3 applies, with every open exposure accepted on the plan's day left off
the list.
