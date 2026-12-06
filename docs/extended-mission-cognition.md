# Extended native mission cognition

The existing CWA_MISSION_COGNITION_MODE=durable-high profile now includes
explicitly admitted initial/review format recovery, continuation replanning,
accumulated review and native task reviews, including the one permitted
format retry. No new profile or authority is introduced.

The original prompt builder is shared with legacy cognition; only durable
mode uses canonical key ordering. Exact claim metadata, mission snapshot,
wire prompt, control generation and the registered mission conversation are
bound to the receipt. Accumulated/native attempts are keyed by mission,
task number and retry ID (or base). Recovery cannot substitute a prior
base receipt for a newly authorized retry.

At startup only a saved response for the matching claimed attempt of the
latest mission may remain pending. An ACK without a response is interrupted.
Local recovery does not call CWA or debit another decision. Continuation
replanning still uses the original fresh remote checkpoint verification
before/after evaluation, and the original finish methods retain authority.
A reuse-only continuation preview is not a model turn.

Raw receipt data is private. Default legacy and the Protected Gateway
transport stay unchanged. No automatic completion, tool isolation claim,
external effect replay, or new mission permissions. Collaboration cognition
is outside this change.
