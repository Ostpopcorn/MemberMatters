# Permissions: target

How MemberMatters decides who may do what, where and when, and the steps that lead
there. Nothing here is built yet. The reasons are in [decisions](decisions.md); the
request is [issue #32](https://github.com/MakersOfSweden/MemberMatters/issues/32).
"The subscription design" means the documents in
[PR #55](https://github.com/MakersOfSweden/MemberMatters/pull/55).

## Words

| Word | Meaning |
| --- | --- |
| Group | A named set of members, such as "Active members", "24/7 access", "Laser users" or "Board". |
| Source | Something that puts a member in a group: a subscription tier, a manual assignment or, later, recorded training. |
| Grant | One row saying that a group or a person may do an action, on a device or in the portal, optionally within a schedule. |
| Action | What a grant allows: `use` for a door or interlock, or a portal permission such as `members.view`. The list is fixed in the code. |
| Block | A row that stops one person from using one device, whatever their grants say. |
| Schedule | Weekly time windows in the site's time zone. |

## The model

| Who | What | Where | When |
| --- | --- | --- | --- |
| Active members | `use` | Front door | Opening hours |
| 24/7 access | `use` | Front door | Always |
| Storage | `use` | Storage interlock | Always |
| Laser users | `use` | Laser interlock | Always |
| Board | `members.view`, `billing.view` | Portal | Always |
| Anna | `use` | CNC interlock | Always, until 30 June |

| Table | Holds |
| --- | --- |
| `Group` | Name, slug, whether it requires an active membership (P6), whether it is exported over OIDC (P13). |
| `GroupTier` | A subscription tier that puts its subscribers in a group. A tier can feed several groups, and a group can have several tiers. |
| `GroupAssignment` | A member assigned to a group by hand: who assigned them, when, why, and an optional end date. |
| `Grant` | A group or a person, an action, an optional device, an optional schedule and an optional end date. |
| `Block` | A person and a device, with who, when and why. |
| `Schedule`, `ScheduleWindow` | A name, and its weekdays with start and end times. |

A grant names its device through `AccessControlledDevice`, the table doors and
interlocks already share, so one column covers both.

"Active members" is built in: everyone whose `Profile.state` is `active`. It
replaces the "Members have access by default" switch on a device.

## Deciding device access

One function answers this for doors, interlocks and the member's access page. Today
each has its own version. The first rule that applies wins:

1. The device is in maintenance lockout: no. The device enforces this, as today.
2. The member's access is paused (`admin_disabled_access`): no.
3. The member is blocked on this device: no.
4. The site requires signing in, the device isn't exempt and the member isn't signed
   in: no.
5. A grant of `use` on this device, given to the member or to a group they are in,
   has not ended and is inside its schedule: yes.
6. Otherwise: no.

The function also returns the reason, such as "via 24/7 access, from the 24/7 add-on"
or "outside your hours, opens at 16:00". The admin page, the member's access page and
the declined-swipe message use it. Today's default message always blames an inactive
membership, which would be wrong for a member who is only outside their hours.

## Schedules

- Windows are in `MM_TIME_ZONE`, follow daylight saving and may cross midnight. A
  grant without a schedule always applies.
- An interlock asks the server on every swipe, so a schedule takes effect at once. A
  session that is already running is not stopped when the window closes.
- A door decides from the tag list it was last sent. When it pings, and at most once
  a minute, its connection works out the list again and sends it if it changed. This
  needs no Celery, and it also repairs a sync that was missed.
- A door that is offline when a window closes keeps its last list until it
  reconnects (P12).

To confirm: how often the firmware pings. MemberMatters calls a device offline after
three minutes without contact, so pings should be more frequent than that.

## Subscriptions

A tier puts its subscribers in groups, and the groups hold the access. Whether a tier
is a membership, an add-on or a locker makes no difference here. This is what lets the
subscription work use free categories instead of the two fixed kinds, `membership` and
`access`.

Västerås, as described in
[issue #68](https://github.com/MakersOfSweden/MemberMatters/issues/68):

| Category | Tier | Puts the member in | Rule when buying |
| --- | --- | --- | --- |
| Membership | Base | Active members, through `Profile.state` | At most one |
| Access | Opening hours | Daytime access | At most one; requires Membership |
| Access | 24/7 | 24/7 access | At most one; requires Membership |
| Storage | Locker | Storage | Several allowed |

The categories and their buying rules belong to the subscription design, not here. A
category needs three settings: how many live subscriptions a member may have in it,
which category it requires, and whether it is the one that drives `Profile.state`.
Exactly one category drives it.

What changes in the subscription design's "Two tiers" section:

- `Subscription.kind` with two fixed values becomes the tier's category.
- `Profile.state` does not gain `member`. A member without door access is an active
  member who is in no group with a door.
- Two named pointer columns don't stretch to any number of categories. One row per
  member and category, with a unique constraint on the pair, does. It also works on
  MySQL, which is why the subscription design avoids partial indexes (D2).

This design asks one function which tiers a member is entitled to. Until a member can
hold several subscriptions, it reads the tier of `Profile.membership_plan` while
`subscription_status` is `active` or `cancelling`. When several subscriptions, or
subscriptions that cover a household, arrive, only that function changes.

A second live subscription has to wait for phase 4 of the subscription design, because
until then the Profile columns are authoritative and can hold only one (D5). Groups,
schedules and portal permissions don't have to wait: different tiers can already give
different access.

## Portal permissions

Views check one permission each instead of the `staff` flag, through Django's
`user.has_perm()`. A first division of today's staff-only views:

| Permission | Views |
| --- | --- |
| `members.view` | `GetMembers`, `SignupProgress`, `MemberAccess` |
| `members.logs` | `MemberLogs` |
| `members.edit` | `MemberProfile`, except the fields below |
| `members.edit_sign_in` | `MemberProfile`: the email and the RFID tag (P11) |
| `members.activate` | `MakeMember`, `MemberAdminDisabledAccess`, `MemberStateLock` |
| `members.message` | `MemberWelcomeEmail`, `MemberSendSms` |
| `billing.view` | `MemberBillingInfo`, `MemberSubscriptionInfo`, `PendingInvoices`, `GetMemberbucksBalanceList`, reading billing check issues |
| `billing.manage` | `MemberCancelMembership`, `MemberEnsureStripeCustomer`, `MarkInvoicePaid`, acknowledging issues and running the billing check |
| `plans.manage` | `ManageMembershipTier`, `ManageMembershipTierPlan` |
| `devices.view` | `AccessSystemStatus`, reading `Doors`, `Interlocks`, `MemberbucksDevices` and `Kiosks` |
| `devices.control` | Bump, lock, unlock, reboot and sync. Can be granted for one device. |
| `devices.manage` | Changing and deleting devices and kiosks |
| `access.configure` | Device grants, blocks and schedules, replacing the authorise and revoke views |
| `groups.assign` | Assigning members to groups that hold no portal permission (P10) |
| `activity.view` | `SwipesList` and `Lastseen` while they are switched off for members |
| `content.manage` | Dashboard cards, `SignupPreview`, `SpaceDirectoryUpdate`, `IssueDetail` while it is switched off for members |
| `meetings.manage` | `Meetings` |
| `metrics.update` | `UpdateStatistics`, `UpdatePromMetrics` |
| Superusers only | `ManageSettings`; groups that hold portal permissions, and what those groups hold (P10) |

The profile API sends the member's permissions, and the menu, the route guard and the
dashboard cards use them instead of `permissions.staff`.

Views that also accept an API key keep doing so. A general API key opens every such
view at once; giving keys their own permissions is left for later.

## OIDC

The `groups` claim in the `membershipinfo` scope gains the slug of each of the member's
groups that has the export switch on.

- `staff`, `admin`, `superuser` and `active` are already in the claim and are
  reserved. Otherwise a group with the slug `admin` would make its members admins in
  any service that trusts that value.
- Any OIDC client can ask for the scope: for a normal sign-in, django-oidc-provider
  does not limit a client to the scopes it is registered with. The export switch is
  what keeps a group private.
- The claim is sent when a member signs in to the service. Leaving a group has no
  effect there until they sign in again.

## Steps

| Step | What it does | Depends on |
| --- | --- | --- |
| 1. Fixes | The first two items under [problems found](#problems-found-in-the-current-code). | Nothing |
| 2. One check | Doors, interlocks and the access page ask one function. It reads today's columns, and nothing else changes. | Coordinating with #63, which edits the tag list |
| 3. Groups and grants | The tables, the migration (P14), groups from tiers and by hand, the reason for each access. | #55 merged, since both change the Profile model and the admin views |
| 4. Portal permissions | Views and menus check permissions; staff move to a "Staff" group. | Step 3 |
| 5. Schedules | Schedules on grants, and the door refresh on ping. | Step 3 |
| 6. OIDC groups | The export switch and the claim. | Step 3 |

## Not planned, but kept possible

Neither part below is designed here. Each lists what the steps above must do so that it
can be added without rework.

### Letting members hand out access

Someone who trains others on the laser should be able to give them access to it, and
someone above them should be able to appoint new trainers. P8 and P9 are the rules that
stop this from going in circles. For the steps above:

- Every assignment records who made it.
- All code that assigns a member to a group goes through one function, which asks a
  second function whether this person may assign to this group. At first the answer
  comes from P10; later it also looks at which groups the person's own groups may
  assign to.

### Training records and Moodle

[Issue #56](https://github.com/MakersOfSweden/MemberMatters/issues/56) asks for a record
of what each member knows, which Moodle can fill. A training record then becomes one more
source for groups. For the steps above:

- Membership of a group is worked out from a list of sources, so a new source needs no
  change to grants, doors or OIDC.
- The access check never calls Moodle (P7). It reads records MemberMatters holds, so it
  doesn't matter whether they arrive by polling, a button or a webhook.
- Sources are independent. When one stops applying, the others still do, so a wiped
  Moodle course cannot remove access that a trainer gave by hand.
- "Trained and subscribed to the workshop" needs two groups at once. Today's rules cover
  only "trained and an active member" (P6). A second, optional group on a grant would
  cover the rest, and can be added later.

The current Moodle code is made for the signup induction and should not be reused as it is
to give access:

- `moodle_get_course_activity_completion_status` counts an activity that was completed
  with a failing grade as completed.
- `moodle_get_user_from_email` finds the member by email, which can be changed. Someone
  who takes over the email of a trained person's Moodle account would take over their
  training. A record should keep the Moodle user ID once the accounts are linked.

## Problems found in the current code

Each was confirmed by running the code on `dev` at `bae68e2`.

| Problem | Where | Solved by |
| --- | --- | --- |
| A member whose access is paused can still start an interlock. | `InterlockConsumer`, `api_access/consumers.py` | Step 1 |
| Any signed-in member can list and delete kiosks. | `Kiosks`, `api_general/views.py` | Step 1 |
| Staff can change a superuser's email, and could then reset their password. | `MemberProfile`, `api_admin_tools/views.py` | Step 4 (P11) |
| Revoking a default door does not last: it returns when the member is deactivated and activated again. | `Profile.add_default_access` | Step 3, as a block |
| Switching a device's default access off also removes access given by hand. | `Doors` and `Interlocks`, `api_admin_tools/views.py` | Step 3 |
| Changing "exempt from sign in" never syncs the door, because the values are compared after the change is saved. | `Doors`, `api_admin_tools/views.py` | Step 5, or a small fix before |
