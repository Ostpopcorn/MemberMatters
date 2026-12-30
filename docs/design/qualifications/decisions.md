# Qualifications: decisions

Each decision behind the qualifications system, with its reason. [Target](target.md)
describes the system these decisions lead to. Decisions here are numbered K.

## The model

### K1. Knowledge and access are separate

A qualification says what someone has shown they can do. A group says what they may use.

**Reason:** they change for different reasons. A laser can be replaced, or a membership
lapse, without anyone forgetting how to use a laser. Separate, the records are also useful
to a space with no interlocks.

### K2. A qualification needs all of its requirements

There is no "either this or that". When someone has met a requirement another way, a
person enters the record by hand and says why.

**Reason:** "you are missing the practical" is easy to show and to understand.
Alternatives would need rules for every combination, and the odd cases are better judged
by a person.

### K3. Records are kept, and holding a qualification is worked out from them

A record is never overwritten or deleted, only withdrawn. Whether someone holds a
qualification is not stored.

**Reason:** after an accident, a site must be able to show who was trained, by whom and
when. A stored "is qualified" would have to be updated on every end date, and gives wrong
access when one is missed.

### K4. The end date is set when the record is made

Changing how long a requirement counts does not change existing records, unless an admin
chooses to update them.

**Reason:** the member was told a date. Shortening a period from two years to one should
not lock out half the members overnight.

## Giving access

### K5. Superusers set up qualifications, and none can lead to an admin permission

A qualification can't be linked to a group that holds an admin permission.

**Reason:** the requirements decide who gets into the group, so changing them amounts to
deciding what the group gives. Without the second rule, a teacher in Moodle could make
someone an admin in MemberMatters.

### K6. A trainer must hold the qualification they sign off

They must also have been appointed for the requirement, and be active and not paused.

**Reason:** someone whose own training has run out should not train others. In PR #72,
too, a trainer always has access to the machine. A site's first trainer gets their records
by hand.

### K7. A qualification can be the only way into its group

This is the default. The group then refuses products, manual assignments and included
groups.

**Reason:** sources add up, so any other source would let in people who aren't trained. It
would also make withdrawing a record pointless, because the other source would still give
access.

### K8. Withdrawing a record and blocking a person are different things

A withdrawn record says the training no longer counts. A block says the person may not use
the device.

**Reason:** trainers judge training and can undo their own judgment. Conduct is for
admins, and a new sign-off must not lift a block.

### K9. Trainers can't change each other's records

Only someone with `qualifications.record`, or later the group that appoints the trainers,
can sign off or withdraw a trainer's record. Nobody can do it to their own.

**Reason:** otherwise a trainer whose record was withdrawn could have a fellow trainer
sign it off again.

### K10. Records don't depend on the membership

When a membership ends, the records stay and their end dates keep running. The group stops
giving access, because it requires an active membership.

**Reason:** a member who comes back after a few months should not have to be trained
again. Interlock access already survives a cancelled membership today.

## Moodle

### K11. Moodle can add records, never remove them

A result that disappears from Moodle changes nothing in MemberMatters.

**Reason:** Moodle can't say why it disappeared. It could be a tidy-up, a course moved to
a new page, or a reset so that members can take the course again. In all three, taking the
access away would be wrong. The cost is that an admin who does mean "everyone must redo
it" has to say so in MemberMatters.

### K12. A Moodle account is linked by its ID

The email is used at most once, to find the account.

**Reason:** an email can change hands, and the new owner would take over the training.

### K13. Moodle's course completion decides, not a count of activities

**Reason:** the course's author knows what passing means. The signup induction counts
finished activities today, and counts one that was completed with a failing grade as done.

## The signup induction

### K14. The induction becomes a qualification, after Moodle

Signup then asks for a record of it. `last_induction` becomes each member's first record.
Signup compares the record's date with `MAX_INDUCTION_DAYS`, as it does with
`last_induction` today, so this doesn't need end dates. Until then, the induction works as
it does now.

**Reason:** it is a training record under another name, and two systems for the same thing
would drift apart. It comes after Moodle because the induction is fetched from there, and
because signup works today and an error there stops new members.

An old induction must not end a membership. Today its age is only checked at signup, and
that stays.

## The app and kiosks

### K15. Qualifications are an app of their own, with their own API

The app is `qualifications` and its API is `/api/qualifications/`. Tables, views and URLs
live together, as in `integrity`. Other apps don't import it, apart from the permission
system once qualifications give access.

**Reason:** this is K1 in the code. Inside `access`, every record would need a door or an
interlock to belong to, and Linköping has no interlocks. On its own, the app can be built
now without touching the code that PR #55 and PR #72 change.

### K16. A kiosk checks a card without signing anyone in

The kiosk identifies itself with its own key and gets back only the answer for its one
qualification.

**Reason:** a yes or no needs no session, and a screen in a workshop is easily left
unattended.

## The order of work

### K17. Each requirement has its own list of trainers until groups exist

When the permission system has groups, each list becomes a group that may sign off the
requirement, and the table goes.

**Reason:** manual sign-offs come first, and groups don't exist yet. The list is small,
holds the same facts as an assignment to a group (who, by whom and when), and can be moved
over without anyone deciding anything.

### K18. Qualifications give access through groups only, never directly to a device

There is no temporary link from a qualification to an interlock while the groups are
missing.

**Reason:** such a link would have to write rows into the interlock's access list and take
them out again. That is a stored copy that can go out of date (K3), and it would mix with
access that people gave by hand. Step 1 doesn't lose by waiting: the records it collects
give access as soon as groups arrive.

## Finding the member

### K19. Each site chooses how trainers find members, and none of the ways is a search

There are three: a waiting list, a lookup by full email or member ID, and a QR code. Only
the waiting list is on at first.

**Reason:** spaces differ in size, in how they train and in what members may know about
each other. In all three, a trainer only learns the name of someone who came to them or
whose details they already have. The waiting list is on because the member takes the first
step, so it reveals nothing they didn't choose to share.

### K20. A QR code is short-lived, and all trainers are told whom it signed off

The code changes every 30 seconds while the session is open, and every trainer of the
requirement gets a summary when it ends.

**Reason:** this is the only way in which the trainer doesn't pick each person. A link
that stays the same can be forwarded, and even 15 minutes is enough for that. The changing
code keeps it in the room, and the email catches what slipped through while the trainer
still remembers who was there. It goes to all trainers so that someone notices if one
trainer's account is misused. The price is more email.
