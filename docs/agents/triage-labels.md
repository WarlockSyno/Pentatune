# Triage Labels

The skills speak in terms of five canonical triage roles. This file maps those roles to the actual label strings used in this repo's issue tracker.

| Label in mattpocock/skills | Label in our tracker | Meaning                                  |
| -------------------------- | -------------------- | ----------------------------------------- |
| `needs-triage`             | `needs-triage`       | Maintainer needs to evaluate this issue  |
| `needs-info`               | `needs-info`         | Waiting on reporter for more information |
| `ready-for-agent`          | `ready-for-agent`    | Fully specified, ready for an AFK agent  |
| `ready-for-human`          | `ready-for-human`    | Requires human implementation            |
| `wontfix`                  | `wontfix`            | Will not be actioned                     |

Plus one local extra, not from the skills vocabulary: `parked` - deferred on
purpose (for example a firmware decision waiting on Warlock, not currently
actionable by anyone).

When a skill mentions a role (e.g. "apply the AFK-ready triage label"), use the corresponding label string from this table.

## Local markdown mode

The agent-facing tracker is local markdown (`docs/agents/issue-tracker.md`), so there are no real labels there. Write the role as a `Status:` line near the top of the issue file, using the same strings:

```
Status: ready-for-agent
```

No label creation step applies to `.scratch/` tickets. Edit the "Label in our tracker" column only if the vocabulary ever has to change.

## GitHub mode

Human-facing work lives as real GitHub Issues on `WarlockSyno/Pentatune` (see
"Kanban board" in `AGENTS.md`). There, the same six strings exist twice:

- as repo labels (`gh label list -R WarlockSyno/Pentatune`), applied to the issue directly;
- as the options of the [project board](https://github.com/users/WarlockSyno/projects/1)'s `Triage` single-select field, so the board can be grouped or filtered by them.

Keep the label set, this table, and the project field's options in sync if
the vocabulary ever changes - none of the three update automatically from
the others.
