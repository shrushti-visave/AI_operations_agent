# Read-only workflow state machine

Milestone 4 implements the first executable stateful workflow. It accepts a typed request with a workflow ID, campaign ID, and date window. It cannot propose, approve, or change a campaign budget.

```mermaid
stateDiagram-v2
    [*] --> RequestValidation
    RequestValidation --> InvalidRequest: schema invalid
    RequestValidation --> CampaignLookup: valid request
    CampaignLookup --> CampaignBlocked: campaign missing
    CampaignLookup --> DataAnalysis: campaign found
    DataAnalysis --> DataBlocked: no rows or analysis unavailable
    DataAnalysis --> PolicyResolution: report available
    PolicyResolution --> PolicyBlocked: no match or conflict
    PolicyResolution --> StaleDataBlocked: analysis stale
    PolicyResolution --> CompletedReadOnly: policy resolved and data fresh
    InvalidRequest --> [*]
    CampaignBlocked --> [*]
    DataBlocked --> [*]
    PolicyBlocked --> [*]
    StaleDataBlocked --> [*]
    CompletedReadOnly --> [*]
```

The graph state records the normalized request, campaign metadata, deterministic analytics result, policy resolution with source hashes, terminal status, error code, and a sequence of workflow events. The local workflow helper uses `workflow_id` as the LangGraph `thread_id`; API calls use an opaque digest of the authenticated actor ID and workflow ID, so public IDs are isolated between actors. SQLite checkpoints persist after graph super-steps; reopening the saver restores the completed state.

Nodes are read-only with respect to campaign and policy data. Their only persistence writes are LangGraph checkpoint records. Each node has a bounded responsibility and uses conditional edges to stop early on invalid or missing inputs. The graph has a 10-step recursion ceiling as a defensive limit.

The local SQLite checkpointer uses an explicit empty msgpack module allowlist. Workflow state is reduced to built-in JSON-like values before checkpointing. This limits checkpoint deserialization to safe types. SQLite is a local development checkpoint backend; the workflow builder accepts a LangGraph checkpointer so deployment can substitute PostgreSQL.
