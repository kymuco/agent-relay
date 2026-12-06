# Durable shared review and goal cognition

Native CWA_COLLABORATION_COGNITION_MODE=durable-high also covers the
independent peer review and shared goal assessment model operations.
Both remain part of the existing shared integration and completion state
machines. A model receipt binds the exact accepted plan, both task results,
owner, deadline, generation, checkpoint where applicable, prompt and local
attachment digest. The existing operation key (including revision head)
is preserved. A claimed operation can resume only if a verified receipt
exists; an ambiguous send is not retried.

The same source evidence is reconstructed from current pinned GitHub
objects. Remote refs, PR identity and shared checkpoint are checked again
outside the ControlState lock. The original shared-plan rows and enabled
owner/permission scope are checked inside short local transactions. A
saved receipt is parsed under the original review/assessment schema and
settled into the existing operation journal before publication or voting.
No additional test run, publication permission, merge or completion is
authorized. Both independent votes and exact integrated test evidence are
still required. Existing uncertain GitHub POST behavior is unchanged.

Legacy remains the default. Protected Gateway is not migrated. Native
attachment bytes are checked locally, not a proof of remote attachment
contents or tool isolation. Dynamic source review/objective assessment
are separate contours and not included here.
