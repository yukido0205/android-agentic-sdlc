# Technical Contract — <EPIC NAME>

> STATUS: 🔓 DRAFT | 🔒 FROZEN — pick one honestly. Frozen means every amendment
> requires bumping `Version` AND adding a signed-off row to `## Amendment log`
> (enforced by `scripts/check-contract-drift.py --git-base <base>`). If amendments
> land without sign-off, mark this as `🔓 DRAFT`.

- **Epic / PRD:** <link, pinned version + commit>
- **Platform / architecture:** <Android MVI (handleIntent) + Clean | iOS MVVM | ...>
- **Version:** 1.0.0  ·  **Owner:** <name>  ·  **Status since:** <date>
- **Consumed by slices:** <Slice A>, <Slice B>, ...

> Cite sections by number (`§1.1`) from slices, steps and questions.

## §1 Shared Data Models

> Only fields EVERY listed slice needs now. Story-private fields do NOT go here.
> Encode rules in types (sealed/enum) so the compiler enforces them.
> Fields the backend doesn't send yet: include them, with an UNKNOWN/safe value.

```kotlin
// or Swift
data class <Model>(
    // field: Type   // note why shared
)
```

## §2 Shared Interfaces (signatures only — no implementation)

```kotlin
interface <Repository/UseCase> {
    // fun ...(): ReturnType
}
```

## §3 Shared UI State / Intent / Event / Navigation keys

> Android MVI, `handleIntent` style — see the repo's workflow §1a. One data-class state;
> finite parts are sealed/enum fields; one-time output is `Event` via `SharedFlow`.

```kotlin
data class <Feature>UiState(
    val data: <Model>? = null,
    val load: LoadState = LoadState.Idle,   // enum/sealed field for finite states
)

sealed class <Feature>Intent {
    data object Refresh : <Feature>Intent()
}

sealed class <Feature>Event {
    data class ShowError(val message: String) : <Feature>Event()
}
// ViewModel entry point: fun handleIntent(intent: <Feature>Intent)
```

## §4 API Schemas & Canonical Fixtures (Drift Control Gate — Optional)

> Treated as CI gates via `python3 scripts/check-contract-drift.py plans/<EPIC>/CONTRACT.md`.
> Omit or leave empty (`n/a`) for local-only / legacy contracts without external API payloads.
> **Kinds:** `happy` (strictly validated against Schema Path), `anomaly` (valid JSON exercising unknown enum / null / missing fields), `error` (validated against Error Schema if provided).

| Contract ID | Endpoint / DTO | Schema Path | Fixture Path | Kind | Contract Test |
|---|---|---|---|---|---|
| C-01 | `GET /v1/<resource>` → `<Dto>` | `contracts/schemas/<resource>.schema.json` | `app/src/test/resources/fixtures/<feature>/<resource>_happy.json` | `happy` | `app/src/test/java/com/app/<feature>/<Feature>ContractTest.kt` |
| C-02 | `GET /v1/<resource>` → `<Dto>` | `contracts/schemas/<resource>.schema.json` | `app/src/test/resources/fixtures/<feature>/<resource>_unknown_enum.json` | `anomaly` | `app/src/test/java/com/app/<feature>/<Feature>ContractTest.kt` |
| C-03 | `GET /v1/<resource>` → `ErrorDto` | `contracts/schemas/error.schema.json` | `app/src/test/resources/fixtures/<feature>/<resource>_500.json` | `error` | `app/src/test/java/com/app/<feature>/<Feature>ContractTest.kt` |

## Not shared (resists Contract creep — not a deferral list)

- <field/behavior a single slice wanted — kept inside that slice, not shared>

## Amendment log

| Version | Date | Change | Approved by |
|---------|------|--------|-------------|
| 1.0.0   | <date> | Initial | <team> |
