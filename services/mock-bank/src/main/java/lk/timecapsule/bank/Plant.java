package lk.timecapsule.bank;

import java.util.Set;

/** What arrives after the decision for one case, and which features it must change. */
public enum Plant {
  LATE_NEW_PHONE("new_device"),
  LATE_OLD_PHONE("new_device"),
  CORRECTED_AMOUNT("avg_amount_30d"),
  WITHDRAWN_DUPLICATE("txn_count_24h", "avg_amount_30d"),
  LATE_FOREIGN_PAYMENT("avg_amount_30d", "countries_7d"),
  MOVED_TO_ANOTHER_CUSTOMER("txn_count_24h", "avg_amount_30d"),
  CORRECTED_MERCHANT,
  LATE_BUT_TOO_OLD,
  NOTHING;

  public static final int CASES_EACH = 10;

  private final Set<String> changes;

  Plant(String... changes) {
    this.changes = Set.of(changes);
  }

  public Set<String> changes() {
    return changes;
  }

  static Plant forCustomer(int index) {
    int group = index / CASES_EACH;
    return group < values().length ? values()[group] : NOTHING;
  }
}
