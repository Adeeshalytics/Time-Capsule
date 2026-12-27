package lk.timecapsule.bank;

import java.time.Instant;

/** A fraud alert that the agent must decide. */
public record Alert(String caseId, String customerId, String transactionId, Instant raisedAt) {}
