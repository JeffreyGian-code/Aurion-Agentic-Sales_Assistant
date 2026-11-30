# Vehicle Sales Assistant

Conversation terminology for the assistant that helps buyers explore vehicles and financing.

## Language

**Session**:
An owner's continuing relationship with the assistant, carrying a **Session budget** independently of the current **Conversation context**.
_Avoid_: Conversation context, chat history

**Conversation turn**:
One buyer message and the assistant's work toward a completed reply within a **Session**; retries of that same message retain the turn's identity.
_Avoid_: Attempt, model call

**Conversation context**:
The completed exchanges available to the assistant when answering a new message; resetting it starts fresh without renewing the **Session budget**.
_Avoid_: Session, session budget

**Session budget**:
The allowance of seven new **Conversation turns** per **Session** in a 24-hour window beginning with the first charged turn, including turns whose attempts fail.
_Avoid_: Model-call limit, conversation context
