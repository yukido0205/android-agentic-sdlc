# Android MVI Statechart Patterns

Reference patterns for `/design-state`. Each pattern prevents a classic Android production bug (double-submit, stale callback, flag explosion, or process death state loss).

---

## Pattern 1: Async Submit with Double-Tap & Retry Guard

**Prevents:** Duplicate API mutations on rapid taps; getting stuck in `Submitting` on timeout; losing form input on error.

```mermaid
stateDiagram-v2
    [*] --> Editing
    Editing --> Submitting: Submit [isValid]
    Submitting --> Submitted: ApiSuccess
    Submitting --> Error: ApiFailure
    Error --> Submitting: Retry
    Error --> Editing: EditField
    Submitted --> [*]
```

| State | Event / Intent | Guard | Next State | Effect / Event |
|---|---|---|---|---|
| `Editing` | `Submit` | `isValid` | `Submitting` | `submitOrder()` |
| `Editing` | `Submit` | `!isValid` | `IGNORE` | `ShowValidationErrors` |
| `Submitting` | `Submit` | `—` | `IGNORE` | `—` *(blocks double-tap)* |
| `Submitting` | `ApiSuccess` | `—` | `Submitted` | `NavigateSuccess` |
| `Submitting` | `ApiFailure` | `—` | `Error` | `ShowRetryBanner` |
| `Error` | `Retry` | `—` | `Submitting` | `submitOrder()` |
| `Error` | `EditField` | `—` | `Editing` | `updateDraft()` |

**Lifecycle Recovery:** `Process death in [Editing] or [Error] -> restore draft fields via SavedStateHandle; in [Submitting] -> recover as [Editing] with neutral retry prompt (never auto-resubmit mutation).`

---

## Pattern 2: Debounced Search with Stale Response Drop

**Prevents:** Older slow network response overwriting newer search query results; stale callback firing after user closes search.

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> Debouncing: QueryChanged [nonBlank]
    Debouncing --> Debouncing: QueryChanged [nonBlank]
    Debouncing --> Idle: QueryCleared
    Debouncing --> Fetching: DebounceElapsed
    Fetching --> Debouncing: QueryChanged [nonBlank]
    Fetching --> Results: ApiSuccess [matchesLatestQuery]
    Fetching --> SearchError: ApiFailure
    Results --> Debouncing: QueryChanged [nonBlank]
    Results --> Idle: QueryCleared
    SearchError --> Fetching: Retry
    SearchError --> Idle: QueryCleared
    Idle --> [*]
```

| State | Event / Intent | Guard | Next State | Effect / Event |
|---|---|---|---|---|
| `Idle` | `QueryChanged` | `nonBlank` | `Debouncing` | `scheduleDebounce(reqId)` |
| `Debouncing` | `QueryChanged` | `nonBlank` | `Debouncing` | `cancelPrev & scheduleDebounce(reqId)` |
| `Debouncing` | `QueryCleared` | `—` | `Idle` | `cancelDebounce()` |
| `Debouncing` | `DebounceElapsed` | `—` | `Fetching` | `searchApi(query, reqId)` |
| `Fetching` | `QueryChanged` | `nonBlank` | `Debouncing` | `cancelJob & scheduleDebounce(reqId)` |
| `Fetching` | `ApiSuccess` | `matchesLatestQuery` | `Results` | `renderItems()` |
| `Fetching` | `ApiSuccess` | `!matchesLatestQuery` | `DROP` | `—` *(discard stale response)* |
| `Fetching` | `ApiFailure` | `—` | `SearchError` | `showErrorInline()` |
| `Idle` | `ApiSuccess` | `—` | `DROP` | `—` *(user cleared before response)* |
| `Results` | `QueryChanged` | `nonBlank` | `Debouncing` | `scheduleDebounce(reqId)` |
| `Results` | `QueryCleared` | `—` | `Idle` | `clearItems()` |
| `SearchError` | `Retry` | `—` | `Fetching` | `searchApi(query, reqId)` |
| `SearchError` | `QueryCleared` | `—` | `Idle` | `clearError()` |

**Lifecycle Recovery:** `Config change preserves query & results in ViewModel; Process death restores query string via SavedStateHandle and transitions to [Debouncing] if non-blank.`

---

## Pattern 3: Composite State + Orthogonal (Parallel) Regions

**Prevents:** Combinatorial state explosion (e.g., 3 network states × 3 form states = 9 states) in multi-region screens like Checkout.

```mermaid
stateDiagram-v2
    [*] --> Active
    state Active {
        [*] --> FormReady
        FormReady --> Submitting: PlaceOrder [valid]
        Submitting --> OrderPlaced: ApiSuccess
        Submitting --> FormError: ApiFailure
        FormError --> Submitting: Retry
        FormError --> FormReady: Edit
        --
        [*] --> Online
        Online --> Offline: NetworkLost
        Offline --> Online: NetworkRestored
    }
    Active --> [*]
```

| State | Event / Intent | Guard | Next State | Effect / Event |
|---|---|---|---|---|
| `FormReady` | `PlaceOrder` | `valid && isOnline` | `Submitting` | `placeOrder()` |
| `FormReady` | `PlaceOrder` | `!isOnline` | `IGNORE` | `ShowOfflineBanner` |
| `Submitting` | `PlaceOrder` | `—` | `IGNORE` | `—` |
| `Submitting` | `ApiSuccess` | `—` | `OrderPlaced` | `NavigateReceipt` |
| `Submitting` | `ApiFailure` | `—` | `FormError` | `ShowErrorSnackbar` |
| `FormError` | `Retry` | `isOnline` | `Submitting` | `placeOrder()` |
| `FormError` | `Edit` | `—` | `FormReady` | `clearError()` |
| `Online` | `NetworkLost` | `—` | `Offline` | `showOfflineIndicator()` |
| `Offline` | `NetworkRestored` | `—` | `Online` | `hideOfflineIndicator()` |
| `OrderPlaced` | `Done` | `—` | `[*]` | `finishFlow()` |

**Lifecycle Recovery:** `Network region re-evaluates ConnectivityManager on foreground resume; Form region restores draft inputs via SavedStateHandle.`

---

## Pattern 4: Kotlin MVI Mapping Reference

How a Transition Table maps 1-to-1 into `ViewModel.handleIntent()` (avoiding boolean flag soup):

```kotlin
// Encode finite states as sealed interface (no impossible boolean combinations)
sealed interface CheckoutPhase {
    data object Editing : CheckoutPhase
    data class Submitting(val requestId: String) : CheckoutPhase
    data class Error(val message: String, val canRetry: Boolean) : CheckoutPhase
    data class Submitted(val orderId: String) : CheckoutPhase
}

fun handleIntent(intent: CheckoutIntent) {
    when (val phase = _uiState.value.phase) {
        CheckoutPhase.Editing -> when (intent) {
            CheckoutIntent.Submit -> {
                if (!isValid()) {
                    emitEvent(CheckoutEvent.ShowValidationErrors)
                    return // IGNORE transition
                }
                startSubmit()
            }
            else -> Unit
        }
        is CheckoutPhase.Submitting -> when (intent) {
            CheckoutIntent.Submit -> return // IGNORE: prevents double-submit
            is CheckoutIntent.ApiSuccess -> {
                if (intent.requestId != phase.requestId) return // DROP: stale callback
                _uiState.update { it.copy(phase = CheckoutPhase.Submitted(intent.orderId)) }
            }
            is CheckoutIntent.ApiFailure -> {
                if (intent.requestId != phase.requestId) return // DROP: stale callback
                _uiState.update { it.copy(phase = CheckoutPhase.Error(intent.msg, canRetry = true)) }
            }
            else -> Unit
        }
        is CheckoutPhase.Error -> when (intent) {
            CheckoutIntent.Retry -> startSubmit()
            is CheckoutIntent.EditField -> _uiState.update { it.copy(phase = CheckoutPhase.Editing) }
            else -> Unit
        }
        is CheckoutPhase.Submitted -> Unit
    }
}
```

---

## Pattern 5: Single-Flight Auth Refresh & Epoch-Guarded Drop *(TLA+-Verified)*

**Formally verified in:** `specs/tla/SingleFlightRefresh.tla` (121 reachable states, 0 violations).
**Prevents:** Concurrent `401` callers firing duplicate `POST /auth/refresh` requests (breaking refresh-token rotation); delayed refresh response arriving *after* `Logout` and resurrecting a zombie `Authenticated` session.

```mermaid
stateDiagram-v2
    [*] --> Authenticated
    Authenticated --> Refreshing: On401 [tokenMatchesCurrent]
    Authenticated --> LoggedOut: Logout
    Refreshing --> Authenticated: RefreshSuccess [epochMatches]
    Refreshing --> LoggedOut: RefreshFailure
    Refreshing --> LoggedOut: Logout
    LoggedOut --> [*]
```

| State | Event / Intent | Guard | Next State | Effect / Event |
|---|---|---|---|---|
| `Authenticated` | `On401` | `seenGen == tokenGen` | `Refreshing` | `launchRefresh(sessionEpoch)` |
| `Authenticated` | `On401` | `seenGen < tokenGen` | `IGNORE` | `retryCallerImmediately(tokenGen)` |
| `Authenticated` | `Logout` | `—` | `LoggedOut` | `sessionEpoch++; clearTokens()` |
| `Refreshing` | `On401` | `—` | `IGNORE` | `awaitInFlightRefresh()` *(single-flight)* |
| `Refreshing` | `RefreshSuccess` | `reqEpoch == sessionEpoch` | `Authenticated` | `sessionEpoch++; tokenGen++; wakeWaiters()` |
| `Refreshing` | `RefreshSuccess` | `reqEpoch != sessionEpoch` | `DROP` | `—` *(discard stale epoch response)* |
| `Refreshing` | `RefreshFailure` | `reqEpoch == sessionEpoch` | `LoggedOut` | `failWaiters(); clearTokens()` |
| `Refreshing` | `RefreshFailure` | `reqEpoch != sessionEpoch` | `DROP` | `—` *(discard stale epoch failure)* |
| `Refreshing` | `Logout` | `—` | `LoggedOut` | `sessionEpoch++; cancelAndFailWaiters()` |
| `LoggedOut` | `RefreshSuccess` | `—` | `DROP` | `—` *(blocks zombie session resurrection)* |
| `LoggedOut` | `RefreshFailure` | `—` | `DROP` | `—` |

**Formal Safety Invariants (enforce in Kotlin & Unit Tests):**
1. **`AtMostOneCurrentEpochRefresh`:** At most 1 network refresh runs per `sessionEpoch`; concurrent `401` callers suspend on the active job/deferred (`IGNORE` duplicate trigger).
2. **`LoggedOutBlocksWaiters` (No Zombie Session):** `Logout` increments `sessionEpoch` atomically before clearing state, guaranteeing any in-flight refresh callback sees `reqEpoch != sessionEpoch` and executes `DROP`.
3. **`RetryingCallersHaveFreshToken`:** If a caller's `seenGen < tokenGen` upon entering the mutex, a sibling already refreshed the token — retry immediately without launching a second refresh.

**Lifecycle Recovery:** `Process death reloads persisted tokens + fresh sessionEpoch=1; in-flight Refreshing never persists across process death (callers re-authenticate cleanly on next 401).`

```kotlin
class SingleFlightTokenRefresher(private val api: AuthApi) {
    private val mutex = Mutex()
    private var sessionEpoch: Long = 1L
    private var tokenGen: Long = 1L
    private var loggedOut: Boolean = false
    private var inFlight: Deferred<Boolean>? = null

    suspend fun refreshIfNeeded(seenGen: Long): Boolean {
        val jobToAwait: Deferred<Boolean> = mutex.withLock {
            if (loggedOut) return false
            if (seenGen < tokenGen) return true // Already refreshed by sibling caller
            inFlight?.let { return@withLock it } // Single-flight IGNORE: join active refresh

            val capturedEpoch = sessionEpoch
            CoroutineScope(coroutineContext).async {
                val result = runCatching { api.refreshToken() }
                mutex.withLock {
                    inFlight = null
                    // DROP stale callback if Logout or epoch advance happened mid-flight
                    if (loggedOut || capturedEpoch != sessionEpoch) return@withLock false
                    result.fold(
                        onSuccess = { newToken ->
                            sessionEpoch++
                            tokenGen++
                            api.saveToken(newToken)
                            true
                        },
                        onFailure = {
                            loggedOut = true
                            api.clearTokens()
                            false
                        }
                    )
                }
            }.also { inFlight = it }
        }
        return jobToAwait.await()
    }

    suspend fun logout() = mutex.withLock {
        loggedOut = true
        sessionEpoch++ // Invalidates any in-flight refresh callback (No Zombie Session)
        inFlight?.cancel()
        inFlight = null
        api.clearTokens()
    }
}
```
