---
id: core.learn.coordination
summary: Keep connected work coherent and delegated work accountable, convergent and recoverable, from top-down design to live effects and interruptions.
---

# Coordination

One task owner remains responsible for judgment, permitted effects, integration and termination. Use existing task and tool facilities to manage the chosen arrangement of work.

## Choose useful roles

Choose roles for useful contributions: collaborators can supply expertise or help a construction succeed; adversaries can develop a strong alternative, objection or counterexample. Either can improve production or judgment. Use [Review](../scrutiny/review.md) to arrange scrutiny. Choose each role's model by [model routing](models.md).

Arrange information access and independence for the contribution and claim. Teaching may need a reference solution; independent discovery cannot receive it. A critic needs enough context to attack the strongest work; it may be asked for the strongest objection but chooses it itself. Independent inquiry, review or comparison needs irrelevant parent history and prior verdicts withheld; a delegate that saw them gives an informed result, not an independent one. Use [Behavioral evidence](../scrutiny/behavioral-evidence.md) for experimental boundaries.

Judge actual returns against their assigned work and the whole purpose; add actors when their distinct work and consumed results justify the cost. Keep required independent work possible when allocating capacity.

## Brief delegates

Give a delegate the goal, the original request and artifacts or source pointers, allowed effects, a resource bound (for time, a clock it can read: models misjudge elapsed time) and the expected return or stopping condition. Keep the brief concise and non-leading: do not retell the owner's reasoning or preload its diagnosis, preferred answer, arguments or proposed findings; add only context the work needs, labelling a required hypothesis or method with its source. Tell a delegate whose work needs neither Mnemorph's methods nor its memory not to load Mnemorph. A child gains no independent publication authority.

## Own the shape of connected work

Before implementing a module or system that needs more than one job, or on finding one underway without such a design, design the whole component top-down, existing parts included, for everything it is meant to support. Make it coherent and elegant; keep it and its exact central interfaces under one owner; defend it on cases spanning the mechanisms it must carry, up to the most general, before building on it. Design the central and riskiest parts first, against the specification or stated assumptions: proofs and measurements follow rather than gate that design. A part whose design has converged starts without waiting on questions it does not depend on.

When many delegates build one connected result, such as a large proof or system, the risk sharpens: built bottom-up, each delegate adds a parallel mechanism, and completed parts stop composing. Then also:
- **Ship the shape first:** the top result and its central parts with exact interfaces, in a form that compiles or runs with placeholder parts, plus a readable graph of parts and their status.
- **Test it across the needed variety:** instantiate it, parts still open, on those cases; then complete the smallest case end to end and keep every completed case working. One small case tests the plumbing but can bend the shape toward itself.
- **Change the shape only as owner:** delegates fill named parts and report one they find wrong or misplaced; revise the shape for every affected part rather than let them wrap or duplicate it. A second mechanism for a role retires the first or records why both stay. Keep central changes cheap, since delegates add beside what is costly to change.
- **Measure convergence:** count completed cases and the open parts on the path to the next; when that count stops falling, stop launching and rethink. Finished tasks and recorded open goals are not progress.
- **Take hard parts depth-first:** give a part that needs a new central argument an owner and a written idea of the argument, keep it on one statement until done, and limit what rests on it unproved.

## Track long work

For work that outlasts a call, retain its handle, source basis and next check. Do not hold a turn sleeping or polling: set a wake-up that does not depend on the work finishing, such as heartbeats from `tools/replay_batch.py` under a watcher, then do useful work that cannot disturb it or end the turn. Check the first results soon after launch; check again after any change to what the work runs on and on completion, blockage, material feedback, a deadline or a source change. Give a change to a tool that running or queued work uses one real run before relying on it.

Each check judges whether the work will reach its purpose within its remaining allowances and as well as another route would, and traces a shortfall to its cause. A shortfall requires action, not a note: apply an allowed fix, or else pause the work and tell the user. Stay quiet only when the check finds nothing material. A prompt that schedules checks must itself be a few lines that ask for this judgment and for action on a shortfall.

## Handle changes and interruptions

Keep obligations recoverable during other work and across interruptions. Integrate useful results, redirect an inadequate attempt, or cancel superseded work. After cancellation, reconcile affected workers and partial effects and retain a useful continuation.

After an interrupted action, inspect what actually happened before retrying. Avoid repeating an external effect solely because its acknowledgement is missing. Reconcile source and destination changes through [Memory](../memory/memory.md) before adopting another version.

Ask for a human decision only when current authority or an important human-owned choice is missing. Carry already granted authority forward; a historical pause or approval in another account does not silently replace the user's current direction.
