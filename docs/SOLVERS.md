# Movement and financial review

The case tools work on admitted sources in the current matter. Keep the original
records and any structured transcriptions separate. Entering an identification,
a time, or a speed in a table does not establish that it is true. The calculations
are conditional review leads. Always check the cited extraction, original,
dates, time basis, identities, account scope and assumptions.

## Communications and locations

Use a headed CSV, TSV or a single worksheet. A synthetic example follows.

```csv
event_id,channel,subject,timestamp,zone,skew_s,lat,lon,radius_m,max_kph,sequence,handle
a,gps,Reed,2025-11-02T05:30:00Z,,2,0,0,10,120,1,r
b,atm,Reed,2025-11-02T05:31:00Z,,2,1,0,20,120,2,r
c,sms,Reed,2025-11-02T01:31:00,America/New_York,8,,,,,4,r
```

A subject is a proposed common identity. A payment or a device location
alone cannot place a person. Handle matches are review leads and cannot
merge identities. Preserve the source timestamp as ISO calendar date and
time to whole seconds. Use an explicit offset or an IANA zone. The third
row is unresolved because a daylight saving transition repeats that hour.
Provide a symmetric clock error bound in seconds. A blank error bound
does not mean zero. For location reasoning supply decimal latitude and
longitude, a location uncertainty radius in meters and an explicit
hypothetical speed limit in km/h. Tower positions do not qualify as device fixes.

## Ownership and transfers

Use separate headed tables. Each date is an ISO calendar day.

```csv
date,owner,issuer,share_class,position,outstanding,split,unknown_pool
2025-01-01,Reed,Crestline,A,50,100,,
2025-01-01,Crestline,Harbor,A,30,100,,
2025-01-02,Reed,Crestline,A,,,2,
2025-01-03,Reed,Crestline,A,REDACTED,200,,40
```

```csv
date,from_account,to_account,amount,currency,transaction_id
2025-01-01,Crestline,Harbor,100.01,USD,Q1
2025-01-02,Harbor,Crestline,100.01,USD,Q2
```

An owner, issuer and class identify one long position. A split is a positive
multiplier. Outstanding shares refer to the entire class. A new snapshot
supersedes that day's post-split quantity. Use an explicit redaction marker
for unavailable positions. The unknown pool is a ceiling on additional
shares attributable to the owner. A transfer ID is a unique confirmation
key across selected documents. A return path for the same amount and currency
does not demonstrate that the same money moved.


## Read a movement result

Mark produced originals as **Discovery production** in the review dossier.
Check the role, version, passage, column names and clock basis before relying
on any comparison. A time extracted from prose has no assumed subject or
location. An explicit camera correction can change its normalized time.
Ambiguous dates, missing time zones, duplicate identifiers and invalid
coordinates require separate review. If a row has an invalid clock or
location, the check also withholds any other parsed observation with
the same event ID. Check disputed observations against the originals.

For each subject, channel and handle, the review flags three consecutive
observations whose full uncertainty windows fit within 60 seconds. It also
flags a gap of at least an hour between groups of windows and missing
sequence numbers. A gap is a feature of the supplied records. It says
nothing about activity outside those records. Check production scope and
how the device or provider allocates sequence numbers.

For a common subject, the travel check considers neighboring observations in
UTC order. It propagates the earliest possible arrival through strictly
ordered runs. Where two windows overlap it compares the pair using the
greatest separation allowed in either order, then starts a new run. This
does not exhaust permutations of overlapping observations. An empty result
cannot establish that a journey was feasible.

The lower distance bound uses a haversine central angle and a conservative
radius of 6,335,400 meters, below both principal radii of curvature on WGS84.
It subtracts each location's uncertainty radius and one extra millimeter,
then rounds down to whole millimeters. Each leg uses the higher of the two
stated speed limits. The solver rounds the lower time bound down to
picoseconds for accumulation and rounds the total up to whole seconds
for comparison with the supplied clock windows. For example, two legs
requiring 2.2 and 1.1 seconds fit a four-second window if the middle
observation allows it.
The result assumes surface travel and the asserted identity. Review other
explanations such as shared devices, clock settings and transfer delays.

A conflict lists integer inequalities of the form `left − right ≤ upper`.
A negative cycle means those conditions cannot all hold together. Removing
any one inequality from the reported cycle breaks that certificate.
The integer certificate lists each leg in whole seconds. It adds the
surplus from rounding legs individually back to the final time limit.
The shortfall therefore counts the additional whole seconds needed
for the complete run.
Offline proofs support up to 128 inequalities with integer bounds of
absolute value below 2^53. Check the full binder's solver gaps for
conflicts that exceed these limits.
The shortfall and minimum required speed show how sensitive the
conclusion is to its premises. The offline check verifies the arithmetic
of the stated inequalities. The reviewer still needs to justify the premises.

## Read a financial result

The graph uses the latest recorded position for each class. Compare the
dates before combining figures across issuers. A missing intervening
calendar month invalidates the carried figures for that class. Redacted
quantities remain unresolved, with bounds where possible. Separate classes
do not establish issuer-wide voting rights. Cyclic holdings and downstream
issuers require manual reconciliation.

Each percentage links to its calculation receipt. The dependency graph
carries numerators and denominators through intermediate products and sums,
then rounds a displayed percentage to at most 12 decimal places. An
equal-valued holding by another owner has a distinct input. Follow the
receipt back to each dated source before treating a number as complete.

A transfer corroborated by multiple identical confirmations contributes
once. Conflicting confirmations with the same transaction ID are excluded.
A recognized transfer row with that ID and incomplete fields can also
prevent reconciliation. A transfer table without a currency column
can still contribute to a separate cash balance series. Check any unit
assumptions before using those balances.
A possible return path uses increasing calendar dates, the same currency
and the same amount. The review shows at most one witness per closing
transfer. Same-day ordering, fees, foreign exchange, pooled funds and
partial repayments require independent analysis.
