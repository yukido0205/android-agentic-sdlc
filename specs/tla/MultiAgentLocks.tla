---- MODULE MultiAgentLocks ----
(***************************************************************************)
(* Formal specification of android-agentic-sdlc's multi-worktree resource  *)
(* coordination protocol (/flow-queue + gradle-build.py + suite-runner.py).*)
(*                                                                         *)
(* Models:                                                                 *)
(*  1. OS-level flock build semaphore slots (scripts/gradle-build.py).     *)
(*  2. Atomic gate-serialized device leases (suite-runner.py).             *)
(*  3. Cross-process Parent -> Terminal.app Child lock handoff             *)
(*     (MAESTRO_LOCK_PARENT_PID / --_terminal-child / --no-wait).          *)
(*  4. Unexpected process crashes (SIGKILL) and stale lease reclamation.   *)
(***************************************************************************)
EXTENDS Naturals, FiniteSets

CONSTANTS
    Agents,      \* e.g. {"A1", "A2"}
    BuildSlots,  \* e.g. {"S1"}
    Devices      \* e.g. {"D1"}

ASSUME Agents /= {} /\ BuildSlots /= {} /\ Devices /= {}

Phases == {
    "Idle",
    "Building",
    "Built",
    "ParentInstalling",
    "HandoffPending",
    "ChildTesting",
    "Done",
    "Crashed"
}

DeviceRoles == {"FREE", "PARENT", "HANDOFF", "CHILD"}

VARIABLES
    pc,           \* [Agents -> Phases]
    buildOwner,   \* [BuildSlots -> Agents \cup {"NONE"}]
    deviceOwner,  \* [Devices -> Agents \cup {"NONE"}]
    deviceRole,   \* [Devices -> DeviceRoles]
    activeDevice  \* [Agents -> Devices \cup {"NONE"}]

vars == <<pc, buildOwner, deviceOwner, deviceRole, activeDevice>>

-----------------------------------------------------------------------------
(* Initial State *)

Init ==
    /\ pc = [a \in Agents |-> "Idle"]
    /\ buildOwner = [s \in BuildSlots |-> "NONE"]
    /\ deviceOwner = [d \in Devices |-> "NONE"]
    /\ deviceRole = [d \in Devices |-> "FREE"]
    /\ activeDevice = [a \in Agents |-> "NONE"]

-----------------------------------------------------------------------------
(* Helper Predicates *)

\* A device lease on disk is reclaimable iff it is unowned OR its recorded
\* owner process crashed (dead PID and bounded handoff grace window expired).
DeviceReclaimable(d) ==
    \/ deviceOwner[d] = "NONE"
    \/ pc[deviceOwner[d]] = "Crashed"

AllTerminated ==
    \A a \in Agents : pc[a] \in {"Done", "Crashed"}

-----------------------------------------------------------------------------
(* Protocol Actions *)

\* 1. Agent acquires an exclusive OS flock Gradle build slot (gradle-build.py)
AcquireBuildSlot(a, s) ==
    /\ pc[a] = "Idle"
    /\ buildOwner[s] = "NONE"
    /\ buildOwner' = [buildOwner EXCEPT ![s] = a]
    /\ pc' = [pc EXCEPT ![a] = "Building"]
    /\ UNCHANGED <<deviceOwner, deviceRole, activeDevice>>

\* 2. Agent finishes compiling APK and releases OS build slot BEFORE device lease
FinishBuild(a, s) ==
    /\ pc[a] = "Building"
    /\ buildOwner[s] = a
    /\ buildOwner' = [buildOwner EXCEPT ![s] = "NONE"]
    /\ pc' = [pc EXCEPT ![a] = "Built"]
    /\ UNCHANGED <<deviceOwner, deviceRole, activeDevice>>

\* 3. Parent suite-runner.py atomically checks & claims device under .gate flock
AcquireDeviceAtomic(a, d) ==
    /\ pc[a] = "Built"
    /\ DeviceReclaimable(d)
    /\ deviceOwner' = [deviceOwner EXCEPT ![d] = a]
    /\ deviceRole' = [deviceRole EXCEPT ![d] = "PARENT"]
    /\ activeDevice' = [activeDevice EXCEPT ![a] = d]
    /\ pc' = [pc EXCEPT ![a] = "ParentInstalling"]
    /\ UNCHANGED <<buildOwner>>

\* 4. Parent finishes --install / preflight and marks handoff lease for Terminal.app
SpawnTerminalHandoff(a, d) ==
    /\ pc[a] = "ParentInstalling"
    /\ activeDevice[a] = d
    /\ deviceOwner[d] = a
    /\ deviceRole[d] = "PARENT"
    /\ deviceRole' = [deviceRole EXCEPT ![d] = "HANDOFF"]
    /\ pc' = [pc EXCEPT ![a] = "HandoffPending"]
    /\ UNCHANGED <<buildOwner, deviceOwner, activeDevice>>

\* 5. External Terminal.app child (--_terminal-child) atomically takes over lease
\*    after verifying inherited_lock_pid matches current owner.
ChildTakeoverLease(a, d) ==
    /\ pc[a] = "HandoffPending"
    /\ activeDevice[a] = d
    /\ deviceOwner[d] = a
    /\ deviceRole[d] = "HANDOFF"
    /\ deviceRole' = [deviceRole EXCEPT ![d] = "CHILD"]
    /\ pc' = [pc EXCEPT ![a] = "ChildTesting"]
    /\ UNCHANGED <<buildOwner, deviceOwner, activeDevice>>

\* 6. Late parent cleanup after child took over is a strict no-op under .gate flock
\*    (parent PID != child PID, so parent never unlinks child's active lease).
ParentLateCleanupNoOp(a, d) ==
    /\ pc[a] = "ChildTesting"
    /\ activeDevice[a] = d
    /\ deviceOwner[d] = a
    /\ deviceRole[d] = "CHILD"
    /\ UNCHANGED vars

\* 7. Headless parent or Terminal child completes Maestro suite and releases lease
FinishTestingAndRelease(a, d) ==
    /\ pc[a] \in {"ParentInstalling", "ChildTesting"}
    /\ activeDevice[a] = d
    /\ deviceOwner[d] = a
    /\ deviceOwner' = [deviceOwner EXCEPT ![d] = "NONE"]
    /\ deviceRole' = [deviceRole EXCEPT ![d] = "FREE"]
    /\ activeDevice' = [activeDevice EXCEPT ![a] = "NONE"]
    /\ pc' = [pc EXCEPT ![a] = "Done"]
    /\ UNCHANGED <<buildOwner>>

\* 8. Unexpected SIGKILL crash at any active stage:
\*    - Kernel immediately drops build flock (buildOwner[s] -> "NONE").
\*    - On-disk device lease stays pointing to crashed agent until atomic reclaim.
AgentCrash(a) ==
    /\ pc[a] \in {"Building", "ParentInstalling", "HandoffPending", "ChildTesting"}
    /\ buildOwner' = [s \in BuildSlots |-> IF buildOwner[s] = a THEN "NONE" ELSE buildOwner[s]]
    /\ activeDevice' = [activeDevice EXCEPT ![a] = "NONE"]
    /\ pc' = [pc EXCEPT ![a] = "Crashed"]
    /\ UNCHANGED <<deviceOwner, deviceRole>>

\* 9. Terminal stuttering step so TLC deadlock checking only flags stuck live agents
Terminated ==
    /\ AllTerminated
    /\ UNCHANGED vars

Next ==
    \/ \E a \in Agents, s \in BuildSlots :
        \/ AcquireBuildSlot(a, s)
        \/ FinishBuild(a, s)
    \/ \E a \in Agents, d \in Devices :
        \/ AcquireDeviceAtomic(a, d)
        \/ SpawnTerminalHandoff(a, d)
        \/ ChildTakeoverLease(a, d)
        \/ ParentLateCleanupNoOp(a, d)
        \/ FinishTestingAndRelease(a, d)
    \/ \E a \in Agents : AgentCrash(a)
    \/ Terminated

Spec == Init /\ [][Next]_vars

-----------------------------------------------------------------------------
(* Safety Invariants *)

TypeOK ==
    /\ pc \in [Agents -> Phases]
    /\ buildOwner \in [BuildSlots -> Agents \cup {"NONE"}]
    /\ deviceOwner \in [Devices -> Agents \cup {"NONE"}]
    /\ deviceRole \in [Devices -> DeviceRoles]
    /\ activeDevice \in [Agents -> Devices \cup {"NONE"}]

\* INV-1: Never allow two active agents to install or run Maestro on the same emulator
DeviceMutualExclusion ==
    \A a1, a2 \in Agents :
        (a1 /= a2 /\ activeDevice[a1] /= "NONE")
            => activeDevice[a1] /= activeDevice[a2]

\* INV-2: Every active agent's lease on disk still records that exact agent as owner
\*        (no silent TOCTOU overwrite and no premature unlink across handoff)
ActiveAgentOwnsLease ==
    \A a \in Agents :
        (pc[a] \in {"ParentInstalling", "HandoffPending", "ChildTesting"})
            => /\ activeDevice[a] /= "NONE"
               /\ deviceOwner[activeDevice[a]] = a

\* INV-3: Strict resource ordering — never hold an emulator lease while building
\*        (eliminates circular wait deadlock between BuildSlots and Devices)
NoHoldAndWait ==
    \A a \in Agents :
        (activeDevice[a] /= "NONE")
            => /\ pc[a] /= "Building"
               /\ \A s \in BuildSlots : buildOwner[s] /= a

\* INV-4: Every active build slot belongs to an agent currently in "Building"
BuildSlotConsistency ==
    \A s \in BuildSlots :
        (buildOwner[s] /= "NONE") => (pc[buildOwner[s]] = "Building")

====
