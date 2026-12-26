# Permissions: target

One table of grants says who may do what, where and when. Members get their access
through groups, which subscriptions, admins and later training records fill. Nothing
here is built yet; the request is
[issue #32](https://github.com/MakersOfSweden/MemberMatters/issues/32).

Numbers such as P6 refer to the [decisions](decisions.md), which give the reason for
each choice. Numbers such as D5 refer to the subscription design in
[PR #55](https://github.com/MakersOfSweden/MemberMatters/pull/55).

## The model

A grant says that a group or a person may do an action, on a device or in the portal. It
can be limited to a schedule and can have an end date.

| Who | What | Where | When |
| --- | --- | --- | --- |
| Active members | `use` | Front door | Opening hours |
| 24/7 access | `use` | Front door | Always |
| Locker 12 | `use` | Lock on locker 12 | Always |
| Laser users | `use` | Laser interlock | Always |
| Board | `members.view`, `billing.view` | Portal | Always |
| Anna | `use` | CNC interlock | Always, until 30 June |

### Words

| Word | Meaning |
| --- | --- |
| Group | A named set of members, such as "Active members", "24/7 access", "Laser users" or "Board". |
| Source | Something that puts a member in a group: a product they subscribe to, a manual assignment, another group they are in or, later, a rental or recorded training. |
| Product | What a subscription is for, such as a membership or 24/7 access. The code calls it a tier (MemberTier) today; the subscription design renames it once subscriptions cover more than membership (D17). A plan is one of its prices. |
| Action | What a grant allows: `use` for a door or interlock, or a portal permission such as `members.view`. The list is fixed in the code. |
| Block | Stops one person from using one device, whatever their grants say. |
| Schedule | Weekly time windows in the site's time zone. |

### Tables

| Table | Holds |
| --- | --- |
| `Group` | Name, slug, whether it requires an active membership (P6), whether it is exported over OIDC (P13). |
| `ProductGroup` | A product and a group that all its subscribers are in. A product can lead to several groups, and a group can have several products. |
| `GroupAssignment` | A member assigned to a group by hand: who assigned them, when, why, and an optional end date. |
| `GroupInclusion` | Two groups: everyone in the first is also in the second (P20). |
| `Grant` | A group or a person, an action, an optional device, an optional schedule and an optional end date. |
| `Block` | A person and a device, with who, when and why. |
| `Schedule`, `ScheduleWindow` | A name, and its weekdays with start and end times. |

A grant names its device through `AccessControlledDevice`, the table doors and
interlocks already share, so one column covers both.

"Active members" is built in: everyone whose `Profile.state` is `active`. It replaces
the "Members have access by default" switch on a device.

### Groups in groups

A group can be included in another. Everyone in the first is then also in the second,
and gets everything it gives (P20). Some examples:

| Everyone in | Is also in | So they get |
| --- | --- | --- |
| Laser trainers | Laser users | The laser |
| 24/7 access | Daytime access | What daytime members can open |
| Board | Hosts | What hosts can see and open |

It works in one direction only: a laser user is not a trainer.

## Deciding device access

One function answers this for doors, interlocks and the member's access page. Today each
has its own version. The first rule that applies wins:

1. The device is in maintenance lockout: no. The device enforces this, as today.
2. The member's access is paused (`admin_disabled_access`): no.
3. The member is blocked on this device: no.
4. The site requires signing in, the device isn't exempt and the member isn't signed in:
   no.
5. A grant of `use` on this device, given to the member or to a group they are in, has
   not ended and is inside its schedule: yes.
6. Otherwise: no.

The function also returns the reason, such as "via 24/7 access, from your subscription"
or "outside your hours, opens at 16:00". The admin page, the member's access page and
the declined-swipe message use it.

Today's default declined-swipe message always blames an inactive membership. That would
be wrong for a member who is only outside their hours.

## Schedules

Windows are in the makerspace's time zone (`MM_TIME_ZONE`), follow daylight saving and
may cross midnight. A grant without a schedule always applies.

- **Interlocks** ask the server on every swipe, so a schedule takes effect at once. A
  session that is already running is not stopped when the window closes.
- **Doors** decide from the tag list they were last sent. When a door pings, and at most
  once a minute, its connection works out the list again and sends it if it changed.
  This needs no Celery, and it also repairs a sync that was missed.
- **Offline doors** keep their last list until they reconnect (P12).

**Open question:** how often does the firmware ping? MemberMatters calls a device
offline after three minutes without contact, so pings should be more frequent than that.

## Subscriptions

A product puts its subscribers in groups, and the groups hold the access. Whether a
product is a membership or an add-on makes no difference to a door. The subscription
work can therefore use free categories instead of the two fixed kinds, `membership` and
`access`.

Västerås, as described in
[issue #68](https://github.com/MakersOfSweden/MemberMatters/issues/68), with a locker
and a storage area added as examples:

| Category | Product | Puts the member in | Rule when buying |
| --- | --- | --- | --- |
| Membership | Base | Active members, through `Profile.state` | At most one |
| Access | Opening hours | Daytime access | At most one; requires Membership |
| Access | 24/7 | 24/7 access | At most one; requires Membership |
| Storage | Locker | The group of the locker they rent | Several allowed, one for each locker |
| Storage | Storage area | The group of the area they rent, and Storage room | Several allowed, one for each area |

The categories and their buying rules belong to the subscription design in
[PR #55](https://github.com/MakersOfSweden/MemberMatters/pull/55). A category needs
four settings:

- how many live subscriptions a member may have in it;
- which category it requires, if any;
- whether its subscriptions end when the required one does. One site may let members on
  a break keep their locker, and another may not;
- whether it is the one that drives `Profile.state`. Exactly one category does.

### Lockers and storage areas

Some products rent out one particular space: a locker with an electronic lock, or a
marked area such as a shelf or a pallet space. There are many of each, so subscribing to
the product "Locker" can't give access by itself, or every renter could open every
locker. The rental decides which one:

- Each space has its own small group. A locker's group has a grant on its lock. An area
  has no lock, so its group has no grant and only records who may use the area.
- The rental links a member, a space and the subscription that pays for it. While it
  lasts, it puts the renter in the space's group.
- The renter can add other members to the group as guests. Guests can't add anyone.
- When the rental ends, the renter and the guests all lose access. The next renter
  starts with an empty group (P17).
- What all renters share comes from the product as usual. If the areas are in a locked
  room, the product "Storage area" puts every renter in a group that opens the room.

[Issue #65](https://github.com/MakersOfSweden/MemberMatters/issues/65) proposes the
locker table, the rental history and the billing, which are not designed here. If that
table holds spaces of different types instead of only lockers, areas need no system of
their own. To the permission system, a rental is one more source for a group.

**The locks.** Every lock is its own device, so that a grant can name it. How it
connects decides the work needed:

| Hardware | What it takes |
| --- | --- |
| One controller and reader for each locker | Works like a door today. |
| One controller and reader for a whole cabinet | A new device type and new messages. A connection stands for one device today, and the open command doesn't say which lock. |

A lock that works like a door keeps its last list while offline (P12), so the previous
renter could still open it. A locker should not be rented out again until its lock has
received the new list.

**Open question:** one controller for each locker, or one for a cabinet?

### Changes to the "Two tiers" plan

- `Subscription.kind` with two fixed values becomes the product's category.
- `Profile.state` does not gain `member`. A member without door access is an active
  member who is in no group with a door.
- Two named pointer columns don't stretch to any number of categories. For categories
  that allow one subscription, one row per member and category, with a unique constraint
  on the pair, does. A subscription for a space is found through its rental instead.
  This also works on MySQL, which is why the subscription design avoids partial indexes
  (D2).

The rest of the plan stays with the subscription work: holding several subscriptions,
the buying rules, and ending an add-on when the membership it requires ends
(`membership_lapsed`).

### Households

There are no add-ons today: a member has one subscription, and it gives one level of
access. When a subscription covers a household
([issue #67](https://github.com/MakersOfSweden/MemberMatters/issues/67)), everyone it
covers is therefore in the same groups. Sharing paid storage, such as a locker, in other
ways is decided after the locker project.

### Timing

One function answers which products a member is entitled to. Until a member can hold
several subscriptions, it reads the product of `Profile.membership_plan` while
`subscription_status` is `active` or `cancelling`. Only that function changes when
several subscriptions, or ones that cover a household, arrive.

The permission system comes first and works with one subscription per member. A second
live subscription has to wait for phase 4 of the subscription design, because until then
the Profile columns are authoritative and can hold only one (D5). When it arrives, a
superuser links each new product to its groups, and grants, doors and OIDC stay as they
are.

Until then, a site can sell combined products. For Västerås:

| Product | Groups besides Active members |
| --- | --- |
| Base | None |
| Base + opening hours | Daytime access |
| Base + 24/7 | 24/7 access |

Each access level has to be its own product (tier). Plans within one product differ only
in price and interval, and always give the same access (P3).

Two things have to wait: paying for the membership and the access at different
intervals, such as yearly and monthly, and renting a space as a subscription of its own.

## Portal permissions

Views check one permission each instead of the `staff` flag, through Django's
`user.has_perm()`. A first division of today's staff-only views:

| Permission | Views |
| --- | --- |
| `members.view` | `GetMembers`, `SignupProgress`, `MemberAccess` |
| `members.logs` | `MemberLogs` |
| `members.edit` | `MemberProfile`, except the email and the RFID tag |
| `members.edit_sign_in` | `MemberProfile`: the email and the RFID tag (P11) |
| `members.activate` | `MakeMember`, `MemberAdminDisabledAccess`, `MemberStateLock` |
| `members.message` | `MemberWelcomeEmail`, `MemberSendSms` |
| `billing.view` | `MemberBillingInfo`, `MemberSubscriptionInfo`, `PendingInvoices`, `GetMemberbucksBalanceList`, reading billing check issues |
| `billing.manage` | `MemberCancelMembership`, `MemberEnsureStripeCustomer`, `MarkInvoicePaid`, acknowledging issues and running the billing check |
| `plans.manage` | `ManageMembershipTier`, `ManageMembershipTierPlan` |
| `devices.view` | `AccessSystemStatus`, reading `Doors`, `Interlocks`, `MemberbucksDevices` and `Kiosks` |
| `devices.control` | Bump, lock, unlock, reboot and sync. Can be granted for one device. |
| `devices.manage` | Changing and deleting devices and kiosks |
| `members.access` | Giving or blocking one member's access to one device, replacing the authorise and revoke views |
| `groups.assign` | Assigning members to groups that hold no admin permission (P10) |
| `content.manage` | Dashboard cards, `SignupPreview`, `SpaceDirectoryUpdate`, `IssueDetail` while it is switched off for members |
| `meetings.manage` | `Meetings` |
| `metrics.update` | `UpdateStatistics`, `UpdatePromMetrics` |
| Superusers only | `ManageSettings`; what each group and product gives; who is in the groups that hold admin permissions (P10) |

Superusers hold every portal permission and are the only ones who can enter the Django
admin. The flag is kept outside this system (P16).

The profile API sends the member's permissions. The menu, the route guard and the
dashboard cards use them instead of `permissions.staff`.

Views that also accept an API key keep doing so. A general API key opens every such view
at once; giving keys their own permissions is left for later.

### What members can see

Pages that show other members' data get a viewing permission each. It can go to any
group: Active members, Hosts, or only Staff (P19).

| Permission | Shows | Today |
| --- | --- | --- |
| `view.last_seen` | Last Seen page: when each active member was last there | `ENABLE_LAST_SEEN_PAGE` |
| `view.swipes` | Recent Swipes page: who used which door or interlock, and when | `ENABLE_RECENT_SWIPES_PAGE` |
| `view.on_site` | Names of the members on site now | `ENABLE_PORTAL_MEMBERS_ON_SITE`, in the browser only |
| `view.members` | Names of all active members, used to choose a proxy | Any account |
| `view.stats` | Statistics page | `ENABLE_STATS_PAGE` |
| `view.webcams` | Webcams page and the camera addresses | `ENABLE_WEBCAMS`; the addresses are sent to anyone |

- **Your own data** needs no permission: your profile, access, billing and swipes.
- **A feature switch and a permission are different things.** A switch says whether the
  site has the feature, such as webcams, Memberbucks or proxy voting. A permission says
  who may see it. The settings for Last Seen, Recent Swipes, members on site and
  statistics only answer "who", so permissions replace them.
- **The API decides.** The menu and the pages follow the member's permissions, but
  hiding a page is never the only protection.
- **Upgrading:** a page that is on goes to Active members and Staff. A page that is off
  goes to Staff only. A new site starts with Last Seen and Recent Swipes for Staff only.
  Statistics are the exception to nothing changing: former members and unfinished
  accounts can see them today, and would no longer.

## OIDC

The `groups` claim in the `membershipinfo` scope gains the slug of each of the member's
groups that has the export switch on. Individual permissions are not exported.

- **Reserved names.** `staff`, `admin`, `superuser` and `active` are already in the
  claim and keep their meaning: staff follows the Staff group, and admin and superuser
  the superuser flag. No other group can use these names. Otherwise a group with the
  slug `admin` would make its members admins in any service that trusts that value.
- **Privacy.** Any OIDC client can ask for the scope: for a normal sign-in,
  django-oidc-provider does not limit a client to the scopes it is registered with. The
  export switch is what keeps a group private.
- **Delay.** The claim is sent when a member signs in to the service. Leaving a group
  has no effect there until they sign in again.

## Trainers

[PR #72](https://github.com/MakersOfSweden/MemberMatters/pull/72) lets trainers give
and remove access to an interlock, and goes ahead on its own. Its rules match P8 and P9:
only admins appoint trainers, and trainers can't appoint or remove each other. The
groups step takes over its data:

| In PR #72 | Becomes |
| --- | --- |
| Members who may use an interlock | A users group for it, with a grant on the interlock |
| Its trainers | A trainers group, included in the users group and with the right to assign to it. They also get their own place in the users group, because today a former trainer keeps plain access. |
| Who gave the access, and when | The same, on the assignment |

Its pages and its member search stay; only what they read and write changes. Trainers
must not lose anything in the change, so the right to assign (P9) is part of that step.

- All code that assigns a member to a group goes through one function. It asks a second
  function whether this person may assign to this group.
- A trainer who is inactive or paused can't use the right, as in PR #72.
- "Shop captains", who appoint the trainers in their area, are one more group above the
  trainers.

A trainer can only remove access that was given by hand. A member who also has access
another way, such as through a product, keeps it, and the trainer sees why. Only an
admin can block them. Rules that let trainers do more may come later.

## Admin screens

Setup that is rarely changed starts in the Django admin. Everyday work is in the portal,
because only superusers can enter the Django admin (P18).

| Task | Who does it | Where |
| --- | --- | --- |
| Create groups, link products to them, give groups device access, set schedules | Superusers | Django admin at first; a portal page later if others need to do it |
| Decide which groups hold admin permissions, and assign members to them | Superusers | Django admin |
| Assign members to other groups | `groups.assign` | Portal: a new list on the member page |
| Give or block one member's access to one device | `members.access` | Portal: the Access tab that exists today |
| Give all active members access to a device | Superusers | Portal: today's "Members have access by default" switch, now for superusers only. It adds or removes a grant. |
| See your own access, and why | Members | Portal: today's access page, with the reason added |
| Add guests to a rented space | The renter | Portal: comes with the locker system |
| Give and remove access to equipment you are a trainer on | Trainers | Portal: the page from PR #72 |

A change made in the Django admin has to reach the doors as well. Today only the
portal's own code sends a door its new list, so saving a grant, a block or a group must
do it, wherever it is saved from.

## API

Today's addresses stay. What changes is who may call each one and what some of them
return, and four endpoints are added for groups.

### What changes

| Endpoint | Today | After | Step |
| --- | --- | --- | --- |
| Everything under `/api/admin/` | Any staff member | One permission each, as listed under Portal permissions | 4 |
| `GET /api/access/permissions/` | Yes or no for each device; ignores pauses | The same answer the device would give; from step 3 also the reason | 2, 3 |
| `PUT /api/access/doors/<id>/authorise/<member>/` | Adds the door; empty reply | Lifts a block, gives access if it is still needed, and returns the result | 3 |
| `PUT /api/access/doors/<id>/revoke/<member>/` | Removes the door; empty reply | Removes access given by hand. If the member still has access another way, it also blocks them. Returns the result. | 3 |
| `PUT /api/admin/doors/<id>/` | `defaultAccess` rewrites every member's access | `defaultAccess` adds or removes one grant, and only superusers can change it | 3 |
| `GET /api/profile/` | `permissions` holds only `staff` | Also lists the member's permissions | 4 |
| Last Seen, Recent Swipes, member names and statistics | Any account. Settings can turn off Last Seen, Recent Swipes and the statistics graphs, but not the names. | Active members and staff only; from step 4 the matching `view.*` permission | 1, 4 |
| `GET /api/config/` | Sends the webcam addresses to everyone | Sends them only to members with `view.webcams`. The settings that permissions replace are left out. | 4 |

Interlocks work like doors, with one difference: a trainer can only remove access given
by hand, and never blocks anyone. The trainer endpoints from PR #72 keep their
addresses.

`GET /api/admin/members/<member>/access/` returns the same kind of list to an admin. As
today, it ignores an inactive membership, so the admin sees what the member would get
back. One device in a list:

```json
{
  "id": 3,
  "name": "Front door",
  "access": false,
  "locked_out": false,
  "offline": false,
  "reason": {"code": "outside_hours", "group": "Daytime access", "opensAt": "16:00"}
}
```

Only `reason` is new. It holds a code instead of a sentence, so that the portal can
translate it. `opensAt` comes with schedules, in step 5.

### What is added

These come with step 3:

| Endpoint | Does |
| --- | --- |
| `GET /api/access/groups/` | Lists the groups you may assign members to |
| `GET /api/admin/members/<member>/groups/` | Shows a member's groups, and where each comes from |
| `PUT /api/access/groups/<id>/members/<member>/` | Assigns a member, with an optional end date and note |
| `DELETE /api/access/groups/<id>/members/<member>/` | Removes an assignment made by hand |

Assigning to a group without the right to do so (P9, P10) gives a 403. Creating groups,
linking products and setting schedules have no endpoints, because that is done in the
Django admin at first (P18). Endpoints for guests come with the locker system.

### What stays the same

- **Devices** use the same messages, so doors and interlocks need no new firmware. A
  cabinet with several locks on one controller would.
- **API keys** open the same endpoints as today.
- **Device control** keeps its addresses: bump, lock, unlock, reboot and sync.

### Scripts that use the API

Fields are added, and `permissions.staff` stays until the portal and other known users
have stopped reading it. Two things can break a script:

- It signs in as staff and uses something that becomes superuser-only: site settings or
  `defaultAccess`.
- It reads a page's on/off setting, or the webcam addresses, from `/api/config/`.

## Steps

The first two steps can start now; the rest follow once PR #55 is merged.

| Step | What it does | Depends on |
| --- | --- | --- |
| 1. Fixes | Members whose access is paused can no longer start an interlock. Only active members and staff can read data about other members. | Nothing |
| 2. One check | Doors, interlocks and the access page ask one function. It reads today's columns, and nothing else changes. | Coordinating with [#63](https://github.com/MakersOfSweden/MemberMatters/pull/63), which edits the tag list |
| 3. Groups and grants | The tables, the migration (P14), groups from products, by hand and from other groups, the trainers from PR #72, the reason for each access. | [#55](https://github.com/MakersOfSweden/MemberMatters/pull/55) merged, since both change the Profile model and the admin views |
| 4. Portal permissions | Views and menus check permissions, the viewing ones included. Staff move to a "Staff" group, and only superusers can enter the Django admin (P16). Until this step, the staff flag stands in for the permissions. | Step 3 |
| 5. Schedules | Schedules on grants, and the door refresh on ping. | Step 3 |
| 6. OIDC groups | The export switch and the claim. | Step 3 |

## Not planned, but kept possible

This part is not designed here. It lists what the steps above must do so that it can be
added without rework.

### Training records and Moodle

[Issue #56](https://github.com/MakersOfSweden/MemberMatters/issues/56) asks for a
record of what each member knows, which Moodle can fill. A training record then becomes
one more source for groups. For the steps above:

- Membership of a group is worked out from a list of sources, so a new source needs no
  change to grants, doors or OIDC.
- The access check never calls Moodle (P7). It reads records MemberMatters holds, so it
  doesn't matter whether they arrive by polling, a button or a webhook.
- Sources are independent. When one stops applying, the others still do, so a wiped
  Moodle course cannot remove access that a trainer gave by hand.
- "Trained and subscribed to the workshop" needs two groups at once. The rules here
  cover only "trained and an active member" (P6). A second, optional group on a grant
  would cover the rest, and can be added later.

The current Moodle code is made for the signup induction and should not be reused as it
is to give access:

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
| Any signed-in member can list and delete kiosks. | `Kiosks`, `api_general/views.py` | Step 4, with the other device views |
| Staff can change a superuser's email, and could then reset their password. | `MemberProfile`, `api_admin_tools/views.py` | Step 4 (P11) |
| Revoking a default door does not last: it returns when the member is deactivated and activated again. | `Profile.add_default_access` | Step 3, as a block |
| Switching a device's default access off also removes access given by hand. | `Doors` and `Interlocks`, `api_admin_tools/views.py` | Step 3 |
| Changing "exempt from sign in" never syncs the door, because the values are compared after the change is saved. | `Doors`, `api_admin_tools/views.py` | PR #72, which fixes it for doors and interlocks |
| A card number and the ID of an authorised kiosk are enough to sign in as a superuser, with full access to the Django admin. | `LoginKiosk`, `api_general/views.py` | Outside this project: kiosks need a restricted sign-in of their own |
| Any account, also a former member or an unfinished signup, can read Last Seen, Recent Swipes, the names of active members and who is on site. The portal hides the two pages from them, but the API doesn't. The last two can be read even with every setting off. | `SwipesList`, `Lastseen` and `Members`, `api_member_tools/views.py`; `Statistics`, `api_metrics/views.py` | Step 1 for active members only; step 4 for the permissions (P19) |
| The webcam addresses are sent to visitors who are not signed in. | `GetConfig`, `api_general/views.py` | Step 4 (P19) |
