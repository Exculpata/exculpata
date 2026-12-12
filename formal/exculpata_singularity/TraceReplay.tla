-------------------------- MODULE TraceReplay ---------------------------
EXTENDS Singularity, TraceData
VARIABLES stream, cursor, ok
obs == Traces[stream]
allvars == <<s, stream, cursor, ok>>
First ==
    /\ stream \in DOMAIN Traces
    /\ cursor = 1
    /\ s = obs[1].state
    /\ ok = (s = Initial /\ obs[1].action = "Start")
Follow ==
    /\ cursor < Len(obs)
    /\ cursor' = cursor + 1
    /\ s' = obs[cursor+1].state
    /\ ok' = Step(s, obs[cursor+1].action, obs[cursor+1].state)
    /\ UNCHANGED stream
Done == cursor = Len(obs) /\ UNCHANGED allvars
Refines == ok /\ (cursor = Len(obs) => s.purged)
Trial == First /\ [][Follow \/ Done]_allvars
=========================================================================
