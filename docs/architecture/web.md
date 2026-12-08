# Web

Reasons that sit behind the web app's code where no feature area's doc covers it. Each `###`
heading under a `## Notes:` section is an anchor, and a `why:` line in the code names it. Each
entry says where its text was moved from.

## Notes: web

### the-yes-no-pair-is-marked

From `web/src/pages/dashboard/NeedCards.tsx:1236`, in `YesNo`:

`data-yes-no` marks the pair whatever its words (Allow / Deny, Accept / Decline, Run it once /
Drop it), so a card that must offer no yes/no is checked for the pair itself; `contents` leaves
the row's layout as it was.

### the-pool-section-keeps-its-read-failure

From `web/src/pages/settings/ToolServerConnections.tsx:13`:

Its read keeps its failure (`ui/loadErrorCensus.test.ts`): a pool that can't be read says so,
with Retry, rather than reading as an empty one. Under the `tools` namespace, so a change on the
Tools page reads it again.

### which-pool-states-the-section-draws

From `web/src/pages/settings/ToolServerConnections.tsx:28`, and its first cell:

The servers count joins the gate: "the pool knows N servers and has opened none" is a real
answer. Only an empty pool is worth hiding.

Servers lead: the denominator the others are read against.

### closed-with-their-chat-waits-for-its-first

From `web/src/pages/settings/ToolServerConnections.tsx:39`:

The one counter tied to a chat's life rather than to pooling, so shown only once it has
happened: a zero beside the others reads as broken, not as not yet.

### the-other-variables-hint-keeps-secrets-out

From `web/src/pages/tools/ToolsPage.tsx:1293`, above `PLAIN_HINT`:

The field's values stay plaintext in mcp.json and go out with every export, so its hint says a
secret does not belong here.

### a-phone-title-has-its-row

From `web/src/ui/HeaderActions.tsx:521`:

A phone's title keeps most of its row (`PHONE_TITLE_SHARE`); read in the measure, which reruns
when it flips.

From `web/src/ui/TopBar.tsx:153`:

On a phone the row is always under the corners: the band between them is a title's three
letters.
