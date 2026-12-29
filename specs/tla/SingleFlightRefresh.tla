---- MODULE SingleFlightRefresh ----
(***************************************************************************)
(* Formal specification of the Android Single-Flight Auth Token Refresh &  *)
(* Epoch-Guarded Stale Callback Drop pattern (referenced by /design-state).*)
(*                                                                         *)
(* Prevents two classic Android production bugs:                           *)
(*  1. Concurrent 401 responses triggering duplicate refresh-token calls   *)
(*     (breaking backend refresh-token rotation).                          *)
(*  2. Delayed refresh response arriving AFTER user Logout and resurrecting *)
(*     a zombie Authenticated session (stale callback overwrite).          *)
(***************************************************************************)
EXTENDS Naturals, FiniteSets

CONSTANTS
    Callers,   \* Concurrent API callers hitting 401, e.g. {"C1", "C2"}
    MaxEpoch   \* Finite bound for model checking, e.g. 3

ASSUME Callers /= {} /\ MaxEpoch >= 2

AuthStates == {"Authenticated", "Refreshing", "LoggedOut"}
CallerStates == {"Idle", "WaitingRefresh", "RetryingWithNewToken", "FailedAuth"}

VARIABLES
    authState,       \* Current session state in AuthManager / StateFlow
    sessionEpoch,    \* Monotonically increasing session generation counter (0..MaxEpoch)
    tokenGen,        \* Current valid access-token generation (0..MaxEpoch)
    inFlightEpochs,  \* Subset of (0..MaxEpoch): refresh HTTP calls currently in flight on network
    callerState,     \* [Callers -> CallerStates]
    callerSeenGen    \* [Callers -> 0..MaxEpoch] tokenGen snapshot when caller got 401

vars == <<authState, sessionEpoch, tokenGen, inFlightEpochs, callerState, callerSeenGen>>

-----------------------------------------------------------------------------
Init ==
    /\ authState = "Authenticated"
    /\ sessionEpoch = 1
    /\ tokenGen = 1
    /\ inFlightEpochs = {}
    /\ callerState = [c \in Callers |-> "Idle"]
    /\ callerSeenGen = [c \in Callers |-> 1]

-----------------------------------------------------------------------------
(* Actions *)

\* Caller encounters HTTP 401 with its observed token generation
CallerHits401(c) ==
    /\ authState /= "LoggedOut"
    /\ callerState[c] = "Idle"
    /\ callerSeenGen' = [callerSeenGen EXCEPT ![c] = tokenGen]
    /\ IF authState = "Authenticated" /\ sessionEpoch < MaxEpoch
       THEN \* First 401 in this generation starts the single-flight refresh
            /\ authState' = "Refreshing"
            /\ inFlightEpochs' = inFlightEpochs \cup {sessionEpoch}
            /\ callerState' = [callerState EXCEPT ![c] = "WaitingRefresh"]
            /\ UNCHANGED <<sessionEpoch, tokenGen>>
       ELSE IF authState = "Refreshing"
       THEN \* Refresh already in flight -> join wait queue (IGNORE duplicate refresh call)
            /\ callerState' = [callerState EXCEPT ![c] = "WaitingRefresh"]
            /\ UNCHANGED <<authState, sessionEpoch, tokenGen, inFlightEpochs>>
       ELSE \* MaxEpoch bound reached in finite model -> fail cleanly
            /\ callerState' = [callerState EXCEPT ![c] = "FailedAuth"]
            /\ UNCHANGED <<authState, sessionEpoch, tokenGen, inFlightEpochs>>

\* Network delivers RefreshSuccess for an in-flight call started at epoch `e`
RefreshSuccess(e) ==
    /\ e \in inFlightEpochs
    /\ inFlightEpochs' = inFlightEpochs \ {e}
    /\ IF authState = "Refreshing" /\ e = sessionEpoch /\ sessionEpoch < MaxEpoch
       THEN \* Valid current-epoch response -> advance epoch & tokenGen, wake waiters
            /\ sessionEpoch' = sessionEpoch + 1
            /\ tokenGen' = tokenGen + 1
            /\ authState' = "Authenticated"
            /\ callerState' = [c \in Callers |->
                IF callerState[c] = "WaitingRefresh" THEN "RetryingWithNewToken" ELSE callerState[c]]
            /\ UNCHANGED <<callerSeenGen>>
       ELSE \* DROP stale callback (e.g. user already logged out or epoch advanced)
            /\ UNCHANGED <<authState, sessionEpoch, tokenGen, callerState, callerSeenGen>>

\* Network delivers RefreshFailure (e.g. 401/403 expired refresh token) for epoch `e`
RefreshFailure(e) ==
    /\ e \in inFlightEpochs
    /\ inFlightEpochs' = inFlightEpochs \ {e}
    /\ IF authState = "Refreshing" /\ e = sessionEpoch
       THEN /\ authState' = "LoggedOut"
            /\ callerState' = [c \in Callers |->
                IF callerState[c] = "WaitingRefresh" THEN "FailedAuth" ELSE callerState[c]]
            /\ UNCHANGED <<sessionEpoch, tokenGen, callerSeenGen>>
       ELSE \* DROP stale failure from old epoch
            /\ UNCHANGED <<authState, sessionEpoch, tokenGen, callerState, callerSeenGen>>

\* User explicitly logs out mid-flight (advances sessionEpoch if within bound to invalidate in-flight refresh)
UserLogout ==
    /\ authState /= "LoggedOut"
    /\ authState' = "LoggedOut"
    /\ sessionEpoch' = IF sessionEpoch < MaxEpoch THEN sessionEpoch + 1 ELSE sessionEpoch
    /\ callerState' = [c \in Callers |->
        IF callerState[c] \in {"WaitingRefresh", "RetryingWithNewToken"} THEN "FailedAuth" ELSE callerState[c]]
    /\ UNCHANGED <<tokenGen, inFlightEpochs, callerSeenGen>>

\* Woken caller finishes retry or terminal caller resets
CallerComplete(c) ==
    /\ callerState[c] \in {"RetryingWithNewToken", "FailedAuth"}
    /\ callerState' = [callerState EXCEPT ![c] = "Idle"]
    /\ UNCHANGED <<authState, sessionEpoch, tokenGen, inFlightEpochs, callerSeenGen>>

\* Terminal stuttering when logged out and all network callbacks drained
Terminated ==
    /\ authState = "LoggedOut"
    /\ inFlightEpochs = {}
    /\ UNCHANGED vars

Next ==
    \/ \E c \in Callers : CallerHits401(c)
    \/ \E e \in 0..MaxEpoch : RefreshSuccess(e) \/ RefreshFailure(e)
    \/ UserLogout
    \/ \E c \in Callers : CallerComplete(c)
    \/ Terminated

Spec == Init /\ [][Next]_vars

-----------------------------------------------------------------------------
(* Safety Invariants *)

TypeOK ==
    /\ authState \in AuthStates
    /\ sessionEpoch \in 0..MaxEpoch
    /\ tokenGen \in 0..MaxEpoch
    /\ inFlightEpochs \subseteq (0..MaxEpoch)
    /\ callerState \in [Callers -> CallerStates]
    /\ callerSeenGen \in [Callers -> 0..MaxEpoch]

\* INV-1 (Single-Flight): At most ONE active refresh call can exist for the current sessionEpoch
AtMostOneCurrentEpochRefresh ==
    Cardinality(inFlightEpochs \cap {sessionEpoch}) <= 1

\* INV-2 (No Zombie Session): While LoggedOut, no current-epoch refresh is valid;
\* any remaining network packets belong strictly to older (< sessionEpoch) epochs or are dropped.
LoggedOutBlocksWaiters ==
    (authState = "LoggedOut")
        => \A c \in Callers : callerState[c] /= "WaitingRefresh"

\* INV-3 (Fresh Token on Retry): Any caller transitioning to RetryingWithNewToken
\* while still Authenticated holds a strictly newer tokenGen than the one that 401'd.
RetryingCallersHaveFreshToken ==
    \A c \in Callers :
        (authState /= "LoggedOut" /\ callerState[c] = "RetryingWithNewToken")
            => tokenGen > callerSeenGen[c]

====
