# Permissions: decisions

Each decision behind the permission system, with its reason. [Target](target.md)
describes the system they add up to. Decisions here are numbered P; those of the
subscription design in
[PR #55](https://github.com/MakersOfSweden/MemberMatters/pull/55) are numbered D.

## The model

**P1. One table of grants says who may do what, where and when.** Device access and
portal permissions are both rows in it.

Reason: "who may use the laser" and "who may open the front door remotely" are the same
kind of question. One table gives one admin page, one history and one place to look.

**P2. A member is in a group while at least one source puts them there.** Membership is
worked out when it is needed, not stored.

Reason: a stored copy has to be updated on every payment, cancellation and end date, and
gives wrong access whenever one is missed.

**P3. A subscription puts a member in groups through its product, not its plan.** The
product is what the code calls a tier today. Its category plays no part in access. For a
locker or a storage area, the rental also decides, because each subscription is for one
particular space (P17).

Reason: a new price becomes a new plan, while the product stays the same (D17). Access
tied to a plan would be lost at every price change. Leaving the category out means a
site can invent new ones without touching access.

**P4. The actions are a fixed list in the code.** Admins decide who holds them, not
which exist.

Reason: an action means nothing unless some code checks it.

**P5. Only a person can be blocked, not a group.** A block outranks every grant, and a
pause outranks everything except a lockout.

Reason: grants that only add up are easy to explain. With group blocks as well, the
answer to "why can't I get in?" would depend on how several groups combine.

**P6. Each group says whether it requires an active membership.** It is on by default.

Reason: most access should end with the membership, but
[issue #65](https://github.com/MakersOfSweden/MemberMatters/issues/65) asks for lockers
that continue without one. A separate payment for access then stops giving access as
soon as the membership lapses, whatever billing does with it.

**P7. The access check reads only MemberMatters' own database.** Stripe and Moodle fill
records in advance; neither is called when someone swipes.

Reason: a door must not depend on another service answering.

## Handing out access

**P8. An assignment stands on its own.** It records who made it, but does not depend on
that person still having the right to make it. The access check never follows the chain
of who appointed whom. Guests in a rented space are the one exception (P17).

Reason: a member trained on the laser is still trained after the trainer leaves. It also
means that a circle of appointments cannot make the check loop. When someone is removed
for abuse, the record of who assigned whom gives an admin the list to review.

**P9. The right to assign only points downwards.** A group can be given the right to
assign members to other groups, as trainers need (PR #72). These rights may never form
a circle, and a group may never assign to itself. Saving a right that would close a
circle is refused, and the check also follows groups included in other groups (P20).

| Group | May assign to |
| --- | --- |
| Laser leads | Laser trainers, Laser users |
| Laser trainers | Laser users |
| Laser users | Nothing |

A training record that puts members in a group is part of the same chain: whoever can
approve the training can, in effect, assign to the group. The check for circles has to
include it.

Reason: without this, two trainers could appoint each other, and removing one would not
last, because the other could bring them back. With it, nobody a person has appointed
can restore that person. The price is that trainers cannot appoint more trainers; a
group above them does that.

**P10. Above the trainers, there are three levels.** What someone may do comes only from
the permissions their groups hold. A site decides whom it trusts by which groups a
superuser gives these permissions to, for example the Board.

- Superusers alone decide what groups and products give: which groups a product leads
  to, and the devices, schedules and permissions of each group. They also assign members
  to groups that hold an admin permission.
- `groups.assign` lets someone assign members to all other groups.
- `members.access` lets someone give or block one member's access to one device.

Site settings are for superusers only. This is a change: staff can read and write stored
settings through the API today, although no page in the portal uses it.

Reason: the group that holds `groups.assign` holds an admin permission, so only a
superuser can add to it. That gives the same guarantee as P9: no circle, and no way to
raise yourself. Holding a permission is not what lets someone hand it out, since an
admin should be able to give laser access without having it.

**P11. Changing someone's email or RFID tag is its own permission.** It is refused when
that person holds an admin permission you don't.

Reason: whoever controls the email can reset the password, and whoever controls the tag
gets the doors. Editing them amounts to becoming that person.

## Time and other services

**P12. Schedules use the site's time zone, and an offline door keeps its last list.**
The door may let someone in after their hours until it reconnects.

Reason: doors have to keep working without the server. Closing the gap would take
schedules in the firmware.

**P13. OIDC exports groups, not permissions, and only groups marked for export.**

Reason: other services map groups to roles of their own, and MemberMatters' permissions
mean nothing to them. Not every group is something to tell every service.

## Introducing it

**P14. Upgrading changes nobody's device access.** The migration turns today's data into
grants:

| Today | Becomes |
| --- | --- |
| A device with default access | A grant to "Active members" |
| A member's access to a door without default access | A personal grant |
| A member's access to an interlock without default access | A place in the interlock's users group, and in its trainers group for a trainer (PR #72) |
| An active member without access to a device with default access | A block, listed for an admin to review |
| `staff` | A "Staff" group holding every permission that is not for superusers only. The flag goes, and with it staff's way into the Django admin (P16). |

An inactive member gets no block, because reactivating them already gives every default
device back today. Personal access to a device that also has default access is not
carried over, because the data doesn't say whether an admin gave it. For interlocks
PR #72 records who did, so access that a person gave is carried over.

Reason for the blocks: revoking a default door is stored today only as a missing row.
Without a block, everyone whose door was taken away would get it back in the upgrade.
Some of the blocks will be members who were merely missed when the default was switched
on, which is why an admin reviews the list.

**P15. It lives in the existing `access` and `api_access` apps.** The tables and the
function that decides are in `access`, and the endpoints in `api_access`. There is no
new app.

Reason: devices, their logs and the endpoints for giving access are already divided this
way, and PR #72 adds to the same two apps. The empty `group` app can't be reused: its
model was removed, but every installation has already run its migrations.

## Superusers

**P16. Superuser is a flag on the account, outside the permission system.** The
permission system can check the flag, but nothing in it can give or remove it: no group,
subscription, training record or portal permission.

| Question | Answer |
| --- | --- |
| What does it open? | The Django admin, which nobody else can enter, and every portal permission. |
| Does it open doors? | No. Superusers get doors and interlocks through groups, like everyone else. |
| Who gives it? | Another superuser in the Django admin, or someone with access to the server, by command. |
| Can it be lost by accident? | The last superuser cannot be removed. The server command is the way back in. |
| How is it guarded? | Every change is logged, and the other superusers are emailed. Signing in with a card at a kiosk still gives full rights until kiosks get a restricted sign-in, which is outside this project. |

The three flags on an account today become one:

- `is_superuser` is the superuser flag, and is all that opens the Django admin.
- `staff` becomes the "Staff" group (P14).
- `admin` goes. An account that has it without `is_superuser` is listed at the upgrade,
  not promoted.

Reason: the Django admin edits the tables directly, the permission tables included, so
whoever can enter it can give themselves anything. If a group could give that right,
whoever assigns members to the group would hold it too. A separate flag also works
before any group exists, and still works when the groups are set up wrongly.

What it changes for staff: little. They can open the Django admin today, but see nothing
there unless a superuser has given them individual Django permissions. Those permissions
stop working.

## Rented spaces

**P17. Each rented space has its own group, and a guest's place in it ends with the
rental.** *Reserved: it applies once spaces can be rented.* A space is a locker or a
storage area. The rental puts the renter in the space's group and lets them add guests.
Each guest assignment names the rental it was made under, and counts only while that
rental lasts.

Reason for ending with the rental: guests borrow the renter's access, unlike a trained
member, who has earned their own (P8). If their places stayed in the group, the next
renter would share the space with the previous renter's guests.

Reason it can't go in circles: the right to add guests comes from the rental, not from
being in the group. A guest never gets it, so nobody the renter has added can add
someone else or bring back a person the renter removed (P9).

Reason for a group for each space: the grant on a locker's lock is set up once, when the
locker is added, and stays the same from renter to renter. An area without a lock works
the same way, with no grant.

## Admin screens

**P18. Setup starts in the Django admin; everyday work is in the portal.** Superusers
create groups, link products, give groups device access and set schedules in the Django
admin. The switch that gives all active members access to a device stays in the portal,
but only for superusers, because it changes what a membership gives.

Reason: a site changes its groups a few times a year, so a page for it can wait.
Assigning members and changing one member's access is regular work for people who are
not superusers, and only superusers can enter the Django admin (P16). Making them
superusers to get in would give them everything.

## Viewing

**P19. What a member can see is a permission, given to groups like any other.** Viewing
permissions (`view.*`) replace the settings that switch a page on or off for members.
The code marks each permission as either viewing or admin:

- A group that holds only viewing permissions counts as an ordinary group, so
  `groups.assign` is enough to add members to it. P10 and P11 are about admin
  permissions only.
- A product can't be linked to a group that holds an admin permission. Otherwise someone
  could buy it.

Reason: Last Seen and Recent Swipes show when people come and go, so a new site starts
with them for Staff only. A setting can only say "every member" or "only staff". Sites
also want something in between, such as hosts who can see who was in last without
becoming staff.

Reason for the two kinds: without them, letting hosts see the Last Seen page would mean
that only a superuser could appoint a host.

## Groups in groups

**P20. A group can be included in another, but never in a circle.** Everyone in the
included group is also in the other one. It is one more source (P2), so grants, doors
and OIDC need no change. These rules keep it safe:

- **No circles.** Inclusions and rights to assign (P9) are checked together. For
  example, if trainers may assign to Apprentices, then Apprentices can't be included in
  Trainers: a trainer could then appoint trainers.
- **Admin rights count through every level.** A group included in one that holds an
  admin permission is treated as holding it too. Only a superuser can assign to it, and
  no product can lead to it (P10, P19).
- **Each group's own rule still applies.** If the outer group requires an active
  membership (P6), an inactive member of the inner group is not in the outer one.
- **The reason shows the path**, such as "via Laser users, because you are in Laser
  trainers".

Reason: without it, every grant for laser users has to be repeated for the trainers, and
one of them is sooner or later forgotten. The price is that adding one inclusion can
give many people access, so the Django admin shows which members and devices it affects
before it is saved.
