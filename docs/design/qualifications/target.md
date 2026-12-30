# Qualifications: target

MemberMatters keeps a lasting record of what each member has shown they know. Trainers
sign members off by hand first. Next, the records put members in the groups of the
permission system, which open doors and machines. Moodle courses and the signup induction
join much later, as more ways to meet a requirement. The request is
[issue #56](https://github.com/MakersOfSweden/MemberMatters/issues/56).

This is a proposal: nothing here is built yet. The reasons are in
[decisions](decisions.md), numbered K.

## The model

Knowledge and access are two separate things (K1). A qualification says what someone has
shown they can do, and a group says what they may use. The two meet in one place: a
qualification can put a member in a group.

```mermaid
flowchart TB
    subgraph knows["What a member has shown: this design"]
        direction LR
        signoff["<b>Trainer sign-off</b><br/>after training in person"] --> records
        hand["<b>Entered by hand</b><br/>always with a reason"] --> records
        moodle["<b>Moodle course</b><br/>later: fetched nightly"] --> records
        records["<b>Records</b><br/>who, what and when"] --> qualification["<b>Qualification</b><br/>held while each requirement<br/>has a valid record"]
    end
    subgraph uses["What a member may use: permission system"]
        direction LR
        group["<b>Group</b><br/>Laser users"] --> grant["<b>Grant</b><br/>may use the laser"] --> device["<b>Door or interlock</b><br/>the laser's interlock"]
    end
    knows -- "puts the member in" --> uses
```

The upper half works on its own. A space without interlocks can use it only to see who has
done what.

### Words

| Word | Meaning |
| --- | --- |
| Qualification | Something a member can be trained in, such as "Laser cutter" or "Site induction". |
| Requirement | One thing a qualification asks for: a trainer's sign-off, another qualification or, later, a Moodle course. All of them are needed (K2). |
| Record | The fact that one member met one requirement on one date, and how. |
| Trainer | Someone who may sign off a requirement. At first each requirement has its own list of trainers; later a group takes its place (K17). |
| Withdraw | To say that a record no longer counts. The record stays, with who withdrew it and why. |
| Block | Stops one person from using one device, whatever they know. It belongs to the permission system. |

Groups, and what they open, belong to a permission system that is developed separately.
This design only needs it from step 2.

## An example

This shows the whole design in use, including Moodle and end dates, which come late. A
site sets up "Laser cutter" with three requirements:

| Requirement | Met by | Counts for |
| --- | --- | --- |
| Site induction | Another qualification | As long as that one is held |
| Laser safety | A Moodle course | 2 years |
| Practical | A sign-off by a laser trainer | No end date |

Erik's way through it:

1. Erik has done the site induction and completes the course in Moodle on 3 March 2027.
   MemberMatters fetches the result that night. Erik's page now says "Missing: Practical".
2. Anna, a laser trainer, shows Erik the machine on 10 March and signs off the practical.
   Erik holds the qualification and is in Laser users, so the laser starts on the next
   swipe.
3. Erik's membership lapses in the autumn. The laser stops, but the records stay. When
   Erik returns in the spring, the laser works again with no new training (K10).
4. In February 2029 Erik gets a reminder that the course runs out on 3 March. Without a
   new one, the laser stops that day and the page says why. The practical still counts.

At first, most qualifications will have one requirement, the practical. The admin page
adds it by itself, so a simple qualification is just a name and its trainers.

## Tables

The system is an app of its own, `qualifications`, with its own tables and its own API
(K15). None of the tables changes the Profile model.

| Table | Holds | Step |
| --- | --- | --- |
| `Qualification` | Name, description, how to get it (text and a link), and whether it is still offered. | 1 |
| `Requirement` | The qualification it belongs to, its kind (a sign-off, or another qualification) and whether a QR code may be used. Moodle courses become a third kind in step 3. | 1 |
| `Trainer` | A requirement and a member who may sign it off, with who appointed them and when. Groups replace it in step 2 (K17). | 1 |
| `Record` | Member, requirement, date met, how it was met, who entered it and a note. If withdrawn: when, by whom and why. | 1 |
| `SignOffRequest` | A member waiting for a sign-off, the requirement and when they asked. | 1 |
| `SignOffSession` | A QR session: trainer, requirement, start, end, how many people, and whether the email has been sent. Its records point to it. | 1 |
| `QualificationGroup` | A qualification and a group that everyone holding it is in, and whether it is the only way in (K7). | 2 |
| `ExternalAccount` | A member and their user ID in Moodle, with when and how they were linked. | 3 |
| `KioskQualification` | A kiosk and the qualification it checks. | 5 |

End dates come in step 6, as two optional columns: how long a requirement counts, and when
a record runs out. Until then, a record counts until someone withdraws it.

One function answers whether a member holds a qualification and what is missing. The
member's page, the kiosk and, later, the access check all use it. The answer is worked out
each time and never stored (K3).

A requirement that is another qualification needs no records of its own. Qualifications
can't require each other in a circle.

### Changing a requirement

- **Adding one** would take the qualification from everyone who holds it. The admin page
  therefore shows who is affected and offers to give them a carried-over record, with an
  end date if they have to catch up.
- **Changing how long it counts** applies to new records only, unless the admin chooses to
  update the existing ones (K4).

## API

Everything is under `/api/qualifications/`:

| Endpoint | Who | What it does | Step |
| --- | --- | --- | --- |
| `GET /` | Members | Lists the qualifications on offer and how to get them | 1 |
| `GET /me/` | Members | Your own: held, or what is missing | 1 |
| `POST` and `DELETE /requirements/<id>/request/` | Members | Asks for a sign-off, or takes the request back | 1 |
| `GET /training/` | Trainers | The requirements you may sign off, who is waiting and who has met them | 1 |
| `POST /requirements/<id>/lookup/` | Trainers | Finds one member by full email or member ID | 1 |
| `POST /requirements/<id>/sessions/` | Trainers | Starts a QR session | 1 |
| `GET` and `DELETE /sessions/<id>/` | The trainer who started it | The current code and the names so far, or ends the session | 1 |
| `POST /sessions/scan/` | Members | Confirms a scanned code and signs you off | 1 |
| `GET /members/<id>/` | `qualifications.view` | One member's qualifications and records | 1 |
| `POST /members/<id>/records/` | Trainers for their own requirements, `qualifications.record` for all | Signs a member off, or enters a record with a reason | 1 |
| `POST /records/<id>/withdraw/` | The same | Withdraws a record, with a reason | 1 |
| `PUT` and `DELETE /requirements/<id>/trainers/<user>/` | `qualifications.record` | Appoints or removes a trainer | 1 |
| `POST /me/check-moodle/` | Members | Fetches your Moodle results now | 3 |
| `POST /kiosk-check/` | Kiosks | Answers for one card | 5 |

A trainer can only post a record for a member who is on their waiting list or whom they
have just looked up. Otherwise the running member IDs would let them skip the lookup and
its limit.

Until the permission system exists, `is_staff` stands in for both permissions.

The app may read profiles, but profiles, access and billing never import it. When it gives
access later, the permission system asks it one question: which groups do this member's
qualifications put them in?

## From qualification to access

A qualification is one more source for a group, next to products and manual assignments.
Grants, doors, schedules and OIDC need no change. One qualification can open several
machines, and doors work the same way as interlocks.

**The only way in.** Sources add up, so a manual assignment to Laser users would let in
someone who was never trained. A qualification can therefore be marked as the only way
into its group, which is the default (K7). The group then refuses products, manual
assignments and included groups. "Is in Laser users" means "is qualified on the laser".

**Exceptions stay visible.** An admin can still give one person access to one device. An
admin page lists everyone who can use a machine without holding its qualification.

**Trained and subscribed.** If a machine needs both a qualification and a paid workshop
add-on, one grant has to require two groups. That is up to the permission system, and it
needs no change here.

**Taking access away** can mean two things, and each has its own button (K8):

| Situation | Action | How it ends |
| --- | --- | --- |
| The member needs more training, or the sign-off was a mistake | Withdraw the record | A new sign-off |
| The member knows how, but broke the rules | Block the member on the device | An admin lifts the block |

## Trainers

In [PR #72](https://github.com/MakersOfSweden/MemberMatters/pull/72), a trainer gives
access to an interlock. Here, the same click records that the member passed the practical,
and access follows from that. The trainer's page can stay almost the same.

Staff appoint the trainers of each requirement. From step 2, those lists become groups,
and the group above them can appoint trainers instead. The rules match PR #72:

- A trainer has been appointed for the requirement, is active and not paused, and holds
  the qualification (K6).
- Nobody can sign off or withdraw their own record.
- Trainers can't sign off or withdraw each other's records. Staff do that at first, and
  later the group that appoints the trainers, for example the shop captains (K9).

### Finding the member to sign off

Trainers can't browse or search the member list. There are three ways to reach the right
person, and each site turns on the ones that fit its policy (K19):

| Way | How it works | What the trainer learns | At first |
| --- | --- | --- | --- |
| Waiting list | The member presses "Ask for sign-off". The requirement's trainers see the request and sign it off or remove it. | The names of those who asked | On |
| Lookup | The trainer types a full email address or a member ID and gets one active member or none. | The name of that one person | Off |
| QR code | The trainer shows a code. A member who scans it and confirms is signed off at once. | The names of those who scanned it | Off |

All three use the same function, so the rules above apply whichever way is used. The
record says which way it was. Staff with `qualifications.record` can always sign anyone
off.

**Waiting list.** A member has at most one open request for each requirement. A request
nobody acts on disappears after 30 days.

**Lookup.** Partial matches give nothing. The member ID on the digital ID card is a
running number, so a trainer could count through it and list every member. Lookups are
therefore limited per trainer and hour, misses included, and each one is logged.

### The QR code

The code gives a sign-off to whoever scans it, so it must not work for anyone outside the
room (K20).

1. The trainer starts a session for one requirement. It lasts 15 minutes unless they
   choose otherwise, up to a limit the site sets. They can also set how many people it is
   for.
2. The code on the trainer's screen changes every 30 seconds, and each one works for a
   minute. A photo sent to a friend is soon useless.
3. The member scans it, signs in if needed and confirms. If the code has run out by then,
   they scan again.
4. Names appear on the trainer's screen as people confirm. The trainer can remove one or
   end the session early.
5. When the session ends, every active trainer of the requirement gets one email: who ran
   the session, who was signed off and when, and a link to withdraw any of them. If nobody
   was, no email is sent.

Sending the email when time runs out needs Celery. On a site without it, or one that
prefers it, the same trainers get an email for each sign-off instead.

An admin can turn the QR code off for a single requirement, for example the practical on a
dangerous machine.

### Moving a machine over

This comes with step 2. Until then, a space with interlocks keeps using the page from
PR #72, and the access it gives there is carried over. Each site then decides when, one
machine at a time. When a superuser links a qualification to a machine's users group:

1. Each manual assignment becomes a record, with the same trainer and date, marked as
   carried over. A member who already has a record keeps that one.
2. The assignments are removed. Otherwise a member whose sign-off is withdrawn would keep
   the access.
3. The trainers group is no longer included in the users group. Trainers now have records
   of their own.
4. Before saving, the page shows who would gain or lose access. Any other source of the
   group has to be removed first.

## Kiosk next to a machine

A kiosk by the laser shows whether you are qualified when you tap your card. It only
informs: it switches nothing on or off, so it also suits spaces without interlocks.

1. An admin chooses which qualification the kiosk checks.
2. The kiosk sends the card number. Nobody is signed in (K16).
3. The answer is the member's first name and one of three results: qualified, not
   qualified with what is missing, or not an active member. An unknown card gets "unknown
   card" and nothing else.

The screen should say "qualified", not "allowed", for as long as MemberMatters stores only
qualifications. When qualifications give access, the same screen can ask the access check
and show its reason.

**What kiosks need first.** Each kiosk needs a key of its own, like the API keys doors and
interlocks can have. The rest of the kiosk code doesn't have to change for this.

## Moodle

Moodle comes in step 3, once sign-offs and access work. A course is then one more kind of
requirement, and nothing already built has to change.

Moodle can add records but never take them away (K11). MemberMatters asks Moodle for
results in advance and stores them, so a door never waits for Moodle.

**Fetching.** A nightly job asks about each linked member who lacks a valid record for a
course. Nobody else needs checking, which keeps the number of calls low. A "Check now"
button does the same at once, for the member or an admin. A site without Celery can run a
command from cron, as for the billing check.

**Webhooks** can come later. A webhook would only say "check this member now", and the
result would still be fetched from Moodle.

**Linking accounts.** MemberMatters stores the member's Moodle user ID once and uses it
from then on (K12). There are two ways to find it:

- **By MemberMatters ID.** Signing in to Moodle through MemberMatters already sends the
  member's ID, as `sub`. If Moodle saves it in its ID number field, the match is exact.
- **By email, the first time only.** This works if exactly one Moodle account has the
  email and it isn't linked to anyone else. An admin can correct a link, and the change is
  logged.

**What counts.** Moodle's own course completion decides, so the course needs completion
criteria, such as a passing grade (K13). Only the course and the completion date are
stored, no grades or answers.

| What happens in Moodle | What MemberMatters does |
| --- | --- |
| All results of a course are wiped | Keeps the records. An admin who wants everyone to redo the course withdraws them in MemberMatters. |
| A member completes the course again | Adds a new record. |
| The same completion is fetched twice | Nothing, even if its record was withdrawn. |
| Moodle doesn't answer | Changes nothing and tries again the next night. Admins are told after several failed nights. |

**Who can open a machine.** Anyone who can edit completions in Moodle can, in effect, give
access. For dangerous machines, add a practical sign-off.

### To test against a real Moodle

These points are unconfirmed:

- [ ] `core_completion_get_course_completion_status` returns the completion date, and what
  it returns for a course without criteria. It takes one member and one course per call.
- [ ] Moodle can save `sub` in the ID number field. A Moodle bug report, MDL-64555, says
  that field stayed empty for new users.
- [ ] How a completion is reset so that a member can redo the course. The plugin
  `local_recompletion` does this on a schedule.
- [ ] Which webhook plugin, if any, works with current Moodle versions.

## Who sees and does what

Two new admin permissions, `qualifications.view` and `qualifications.record`, join those
of the permission system.

| Who | Sees | Does |
| --- | --- | --- |
| Member | Their own qualifications: held or missing, and how to get the rest | Later, asks for a new check of a Moodle course |
| Trainer | Members' status for the qualifications they train | Signs off and withdraws the practical |
| `qualifications.view` | Every member's records and their history | Nothing |
| `qualifications.record` | The same | Enters or withdraws any record, with a reason, and appoints trainers. Later, corrects Moodle links |
| Superuser | Everything | Sets up qualifications and, later, links them to groups (K5) |

Superusers create qualifications in the Django admin. Records are entered in the portal.

Entering a record by hand also covers what the system doesn't model, such as training at
another makerspace or a course taken before MemberMatters.

**Reminders** come with end dates (step 6). The member gets an email before a record runs
out and another when it has. The site sets how long before.

**Former members.** Records stay when a membership ends. When a former member's personal
information is removed, their records are anonymised with the rest, as planned for
payments in [PR #55](https://github.com/MakersOfSweden/MemberMatters/pull/55).

## Steps

Manual sign-offs come first and access second. Step 1 can start now. Step 2 needs the
groups of the permission system, and those wait for
[PR #55](https://github.com/MakersOfSweden/MemberMatters/pull/55), so that work decides
when qualifications can open anything (K18).

| Step | What it does | Depends on |
| --- | --- | --- |
| 1. Records and sign-offs | The app, its tables and its API. Staff appoint trainers, trainers sign members off, and members see their own qualifications. Built in three parts that each work alone: the waiting list, the lookup, the QR code. | Nothing |
| 2. Access | Qualifications fill groups, trainer lists become groups, and machines from PR #72 can be moved over one by one. | Step 1, and the permission system's groups and grants |
| 3. Moodle | A course as a kind of requirement, linked accounts, the nightly check and "Check now". | Step 1, and the tests against a real Moodle |
| 4. Induction | The signup induction becomes a qualification, and `last_induction` its first records (K14). | Step 3 |
| 5. Kiosk | A kiosk by a machine shows whether you are qualified. | Step 1, and a key for each kiosk |
| 6. End dates | Records can run out, with reminders by email. | Step 1, and a site that needs it |

Steps 5 and 6 have no fixed place in the order. Either can come any time after step 1.

### Not planned, but kept possible

- **More ways onto the waiting list.** A tap on a kiosk, or a refused tap on an interlock,
  could add the member. A trainer still signs them off from their own login, because a
  card is only a number and can be lost or copied.
- **Scanning a member's digital ID.** The card on the profile page has a QR code that
  lasts 10 minutes, but nothing reads it today. A trainer could scan it instead of typing
  a member ID.
- **Use it or lose it.** A qualification runs out after a year without using the machine.
  The interlock log already has the data.
- **Supervised use.** A member in training may use a machine while a trainer is signed in
  on it.
- **Other course systems.** Canvas, which the signup induction supports today, would be
  one more way to meet a requirement.

## What this asks of current work

### PR #72

It can go ahead, with one addition: **log every grant, revoke and change of trainer**.
Today a revoke deletes the row and nothing is logged. Making a user a trainer replaces who
first gave them access, and when. Those rows are the training history this design carries
over, and what is lost can't be recovered.

Its first two open questions get these answers:

- **A `source` on grants** is not needed for Moodle. Moodle results become records of
  their own and never touch a trainer's grants.
- **Doors, or a layer above devices:** the layer above. A qualification fills a group, and
  the group can have both doors and interlocks.

## Open questions

1. **Does wiping a course in Moodle ever mean "everyone must redo it"?** The design says
   no (K11), and asks an admin to withdraw the records instead. It matters from step 3.
2. **May a kiosk show the member's first name?** It confirms that the right card was read,
   but anyone standing there sees it. It matters from step 5.
