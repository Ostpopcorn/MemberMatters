# Permissions: decisions

The decisions behind the permission system, each with its reason. [Target](target.md)
describes the system they add up to. Decisions here are numbered P, and those of the
subscription design D.

A decision that is reversed stays in this file, next to the decision that replaces it.

## The model

**P1. One table of grants says who may do what, where and when.** Device access and
portal permissions are both rows in it.

Reason: "who may use the laser" and "who may open the front door remotely" are the same
kind of question. One table gives one admin page, one history and one place to look.

**P2. A member is in a group while at least one source puts them there.** Membership is
worked out when it is needed, not stored.

Reason: a stored copy has to be updated on every payment, cancellation and end date, and
gives wrong access whenever one is missed.

**P3. A subscription puts a member in groups through its tier, not its plan.** The
subscription's category plays no part in access.

Reason: a new price becomes a new plan, while the tier stays the same (D17). Access tied
to a plan would be lost at every price change. Leaving the category out means a site can
invent new ones without touching access.

**P4. The actions are a fixed list in the code.** Admins decide who holds them, not which
exist.

Reason: an action means nothing unless some code checks it.

**P5. Only a person can be blocked, not a group.** A block outranks every grant, and a
pause outranks everything except a lockout.

Reason: grants that only add up are easy to explain. With group blocks as well, the answer
to "why can't I get in?" would depend on how several groups combine.

**P6. Each group says whether it requires an active membership.** It is on by default.

Reason: most access should end with the membership, but
[issue #65](https://github.com/MakersOfSweden/MemberMatters/issues/65) asks for lockers
that continue without one. A separate payment for access then stops giving access as soon
as the membership lapses, whatever billing does with it.

**P7. The access check reads only MemberMatters' own database.** Stripe and Moodle fill
records in advance; neither is called when someone swipes.

Reason: a door must not depend on another service answering.

## Handing out access

**P8. An assignment stands on its own.** It records who made it, but does not depend on
that person still having the right to make it. The access check never follows the chain of
who appointed whom.

Reason: a member trained on the laser is still trained after the trainer leaves. It also
means that a circle of appointments cannot make the check loop. When someone is removed for
abuse, the record of who assigned whom gives an admin the list to review.

**P9. The right to assign only points downwards.** *Reserved: it applies once members can
hand out access.* A group can be given the right to assign members to other groups, but
these rights may never form a circle, and a group may never assign to itself. Saving a
right that would close a circle is refused.

| Group | May assign to |
| --- | --- |
| Laser leads | Laser trainers, Laser users |
| Laser trainers | Laser users |
| Laser users | Nothing |

A training record that puts members in a group is part of the same chain: whoever can
approve the training can, in effect, assign to the group. The check for circles has to
include it.

Reason: without this, two trainers could appoint each other, and removing one would not
last, because the other could bring them back. With it, nobody a person has appointed can
restore that person. The price is that trainers cannot appoint more trainers; a group above
them does that.

**P10. Until then, there are three levels.**

- Superusers decide which portal permissions a group holds, and assign members to groups
  that hold any.
- `groups.assign` lets someone assign members to all other groups.
- `access.configure` lets someone change device grants, blocks and schedules.

Site settings are for superusers only. This is a change: staff can read and write stored
settings through the API today, although no page in the portal uses it.

Reason: the group that holds `groups.assign` holds a portal permission, so only a superuser
can add to it. That gives the same guarantee as P9: no circle, and no way to raise yourself.
Holding a permission is not what lets someone hand it out, since an admin should be able to
give laser access without having it.

**P11. Changing someone's email or RFID tag is its own permission, and is refused when that
person holds a portal permission you don't.**

Reason: whoever controls the email can reset the password, and whoever controls the tag gets
the doors. Editing them amounts to becoming that person.

## Time

**P12. Schedules use the site's time zone, and an offline door keeps its last list.** The
door may let someone in after their hours until it reconnects.

Reason: doors have to keep working without the server. Closing the gap would take schedules
in the firmware.

## Other services

**P13. OIDC exports groups, not permissions, and only groups marked for export.**

Reason: other services map groups to roles of their own, and MemberMatters' permissions mean
nothing to them. Not every group is something to tell every service.

## Introducing it

**P14. Upgrading changes nobody's device access.** The migration turns today's data into
grants:

| Today | Becomes |
| --- | --- |
| A device with default access | A grant to "Active members" |
| A member's access to a device without default access | A personal grant |
| An active member without access to a device with default access | A block, listed for an admin to review |
| `staff` | A "Staff" group holding every permission that is not for superusers only. The flag stays, because it opens the Django admin. |

An inactive member gets no block, because reactivating them already gives every default
device back today. Personal access to a device that also has default access is not carried over, because the
data doesn't say whether an admin gave it.

Reason for the blocks: revoking a default door is stored today only as a missing row. Without
a block, everyone whose door was taken away would get it back in the upgrade. Some of the
blocks will be members who were merely missed when the default was switched on, which is why
an admin reviews the list.

**P15. The new app is not called `group`.** That name belongs to an app whose model was
removed but whose migrations every installation has already run.
