package lk.timecapsule.bank;

import java.time.Instant;
import java.util.List;
import java.util.Set;

/** A whole data set: what arrives before the decisions, what arrives after, and the answers. */
public record Bank(
    Instant asOf, List<Event> before, List<Event> after, List<Alert> alerts, AnswerKey answers) {

  public enum Phase {
    BEFORE,
    AFTER
  }

  public List<Event> events(Phase phase) {
    return phase == Phase.BEFORE ? before : after;
  }

  public record AnswerKey(List<Change> changes, List<Bad> bad, int repeats, int goodBefore) {}

  public record Change(
      Plant plant, String caseId, String customerId, String source, String key, int revision,
      Set<String> features) {}

  /** A planted bad record. {@code key} is missing when the record cannot be read at all. */
  public record Bad(String source, String key, String problem) {}
}
