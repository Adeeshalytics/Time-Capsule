package lk.timecapsule.bank;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Random;
import lk.timecapsule.bank.Bank.AnswerKey;
import lk.timecapsule.bank.Bank.Bad;
import lk.timecapsule.bank.Bank.Change;
import tools.jackson.databind.json.JsonMapper;

/** Builds the same data for the same seed, size and moment. */
public final class Generator {

  private static final JsonMapper JSON = JsonMapper.builder().build();
  private static final Map<String, BigDecimal> LKR_RATES =
      Map.of(
          "LKR", BigDecimal.ONE,
          "USD", new BigDecimal("300.00"),
          "EUR", new BigDecimal("325.00"));
  private static final List<String> FIRST =
      List.of("Nimali", "Kasun", "Tharindu", "Fathima", "Dilani", "Ravi", "Sanduni", "Ashan");
  private static final List<String> LAST =
      List.of("Perera", "Fernando", "Silva", "Nazeer", "Jayasuriya", "Kumar", "Bandara");
  private static final List<String> MERCHANTS =
      List.of("Keels", "Cargills", "Odel", "Fuel Mart", "City Pharmacy", "Book Corner");
  private static final int REPEAT_EVERY = 97;

  private final long seed;
  private final int customers;

  public Generator(long seed, int customers) {
    int planted = Plant.values().length * Plant.CASES_EACH;
    if (customers < planted) {
      throw new IllegalArgumentException("at least " + planted + " customers are needed");
    }
    this.seed = seed;
    this.customers = customers;
  }

  public Bank generate(Instant asOf) {
    return new Run(asOf.truncatedTo(ChronoUnit.SECONDS)).build();
  }

  private final class Run {
    private final Random random = new Random(seed);
    private final Instant asOf;
    private final List<Event> before = new ArrayList<>();
    private final List<Event> after = new ArrayList<>();
    private final List<Alert> alerts = new ArrayList<>();
    private final List<Change> changes = new ArrayList<>();
    private final List<Bad> bad = new ArrayList<>();
    private int transactions;
    private int sightings;

    Run(Instant asOf) {
      this.asOf = asOf;
    }

    Bank build() {
      for (int index = 0; index < customers; index++) {
        addCustomer(index);
      }
      int good = before.size();
      int repeats = addRepeats();
      addBadRecords();
      var answers = new AnswerKey(List.copyOf(changes), List.copyOf(bad), repeats, good);
      return new Bank(
          asOf, List.copyOf(before), List.copyOf(after), List.copyOf(alerts), answers);
    }

    private void addCustomer(int index) {
      String customer = "C%04d".formatted(index + 1);
      send(before, "customers", profile(customer, index));

      String phone = "phone-" + customer + "-1";
      for (int day = 29; day >= 1; day -= 4) {
        send(before, "devices", sighting(customer, phone, ago(Duration.ofDays(day))));
      }

      // Everyday payments stay between two and 29 days old, so windows have clear edges.
      int everyday = 6 + random.nextInt(8);
      for (int count = 0; count < everyday; count++) {
        Duration age = Duration.ofMinutes(2 * 1440 + random.nextInt(27 * 1440));
        send(before, "transactions", payment(customer, ago(age), rupees(500, 9_000), "LKR", "LK"));
      }
      Map<String, Object> corrected =
          payment(customer, ago(Duration.ofDays(3)), rupees(500, 900), "LKR", "LK");
      Map<String, Object> earlier =
          payment(customer, ago(Duration.ofHours(5)), rupees(500, 9_000), "LKR", "LK");
      Map<String, Object> alerted =
          payment(customer, ago(Duration.ofMinutes(8)), rupees(20_000, 90_000), "LKR", "LK");
      send(before, "transactions", corrected);
      send(before, "transactions", earlier);
      send(before, "transactions", alerted);

      if (index >= Plant.values().length * Plant.CASES_EACH) {
        return;
      }
      String caseId = "case-" + (1001 + index);
      alerts.add(
          new Alert(
              caseId,
              customer,
              (String) alerted.get("transaction_id"),
              (String) alerted.get("amount_lkr"),
              asOf));
      plant(Plant.forCustomer(index), caseId, customer, corrected, earlier);
    }

    private void plant(
        Plant plant,
        String caseId,
        String customer,
        Map<String, Object> corrected,
        Map<String, Object> earlier) {
      String secondPhone = "phone-" + customer + "-2";
      switch (plant) {
        case LATE_NEW_PHONE -> {
          var seen = sighting(customer, secondPhone, ago(Duration.ofMinutes(30)));
          change(plant, caseId, "devices", seen);
        }
        case LATE_OLD_PHONE -> {
          var recent = sighting(customer, secondPhone, ago(Duration.ofHours(2)));
          send(before, "devices", recent);
          var old = sighting(customer, secondPhone, ago(Duration.ofDays(3)));
          change(plant, caseId, "devices", old);
        }
        case CORRECTED_AMOUNT -> {
          var amount = new BigDecimal((String) corrected.get("amount")).multiply(BigDecimal.TEN);
          var fixed = revise(corrected, "amount", text(amount));
          fixed.put("amount_lkr", text(amount));
          change(plant, caseId, "transactions", fixed);
        }
        case WITHDRAWN_DUPLICATE ->
            change(plant, caseId, "transactions", revise(earlier, "withdrawn", true));
        case LATE_FOREIGN_PAYMENT -> {
          var abroad =
              payment(customer, ago(Duration.ofDays(2)), new BigDecimal("250.00"), "USD", "SG");
          change(plant, caseId, "transactions", abroad);
        }
        case MOVED_TO_ANOTHER_CUSTOMER -> {
          // The new owner is a customer without a case, so only this case is affected.
          String owner = "C%04d".formatted(customers);
          change(plant, caseId, "transactions", revise(earlier, "customer_id", owner), customer);
        }
        case CORRECTED_MERCHANT ->
            change(plant, caseId, "transactions", revise(earlier, "merchant", "Corrected Name"));
        case LATE_BUT_TOO_OLD -> {
          var old =
              payment(customer, ago(Duration.ofDays(40)), rupees(500, 9_000), "LKR", "LK");
          change(plant, caseId, "transactions", old);
        }
        case NOTHING -> {}
      }
    }

    private void change(Plant plant, String caseId, String source, Map<String, Object> record) {
      change(plant, caseId, source, record, (String) record.get("customer_id"));
    }

    private void change(
        Plant plant, String caseId, String source, Map<String, Object> record, String affected) {
      send(after, source, record);
      String key = (String) record.get(keyOf(source));
      int revision = (int) record.get("revision");
      changes.add(new Change(plant, caseId, affected, source, key, revision, plant.changes()));
    }

    private int addRepeats() {
      List<Event> repeats = new ArrayList<>();
      for (int index = 0; index < before.size(); index += REPEAT_EVERY) {
        repeats.add(before.get(index));
      }
      before.addAll(repeats);
      return repeats.size();
    }

    private void addBadRecords() {
      String customer = "C%04d".formatted(customers - 1);
      Instant when = ago(Duration.ofDays(5));
      var negative = payment(customer, when, new BigDecimal("-50.00"), "LKR", "LK");
      var zero = payment(customer, when, new BigDecimal("0.00"), "LKR", "LK");
      var currency = payment(customer, when, new BigDecimal("50.00"), "LKR", "LK");
      currency.put("currency", "XYZ");
      var noTime = payment(customer, when, new BigDecimal("50.00"), "LKR", "LK");
      noTime.put("occurred_at", null);
      var noZone = payment(customer, when, new BigDecimal("50.00"), "LKR", "LK");
      noZone.put("occurred_at", "2026-01-01T10:00:00");
      addBad("transactions", negative, "amount");
      addBad("transactions", zero, "amount");
      addBad("transactions", currency, "currency");
      addBad("transactions", noTime, "well_formed");
      addBad("transactions", noZone, "well_formed");

      var hiddenName = sighting(customer, "phone-x", when);
      hiddenName.put("owner_full_name", "Nimali Perera");
      scatter("devices", hiddenName);
      bad.add(new Bad("devices", null, "readable"));
      before.add(
          random.nextInt(before.size()),
          new Event(
              "transactions", customer, "{\"broken\":".getBytes(StandardCharsets.UTF_8)));
      bad.add(new Bad("transactions", null, "readable"));
    }

    /** Bad records turn up anywhere in a feed, not together at the end. */
    private void scatter(String source, Map<String, Object> record) {
      var event =
          new Event(source, (String) record.get("customer_id"), JSON.writeValueAsBytes(record));
      before.add(random.nextInt(before.size()), event);
    }

    private void addBad(String source, Map<String, Object> record, String problem) {
      scatter(source, record);
      bad.add(new Bad(source, (String) record.get(keyOf(source)), problem));
    }

    private Map<String, Object> profile(String customer, int index) {
      Map<String, Object> record = new LinkedHashMap<>();
      record.put("profile_id", "profile-" + customer);
      record.put("customer_id", customer);
      record.put("revision", 1);
      record.put("updated_at", ago(Duration.ofDays(60)).toString());
      record.put("name", pick(FIRST) + " " + pick(LAST));
      record.put("phone", "+9470%07d".formatted(index));
      record.put("account_number", "0000%08d".formatted(random.nextInt(100_000_000)));
      record.put("segment", index % 5 == 0 ? "business" : "retail");
      return record;
    }

    private Map<String, Object> sighting(String customer, String device, Instant seen) {
      Map<String, Object> record = new LinkedHashMap<>();
      record.put("device_event_id", "D%06d".formatted(++sightings));
      record.put("customer_id", customer);
      record.put("revision", 1);
      record.put("seen_at", seen.toString());
      record.put("device_id", device);
      return record;
    }

    private Map<String, Object> payment(
        String customer, Instant when, BigDecimal amount, String currency, String country) {
      Map<String, Object> record = new LinkedHashMap<>();
      record.put("transaction_id", "T%06d".formatted(++transactions));
      record.put("customer_id", customer);
      record.put("revision", 1);
      record.put("occurred_at", when.toString());
      record.put("amount", text(amount));
      record.put("currency", currency);
      record.put("amount_lkr", text(amount.multiply(LKR_RATES.get(currency))));
      record.put("country", country);
      record.put("merchant", pick(MERCHANTS));
      return record;
    }

    private Map<String, Object> revise(Map<String, Object> record, String field, Object value) {
      Map<String, Object> revised = new LinkedHashMap<>(record);
      revised.put("revision", (int) record.get("revision") + 1);
      revised.put(field, value);
      return revised;
    }

    private Instant ago(Duration age) {
      return asOf.minus(age);
    }

    private BigDecimal rupees(int from, int to) {
      return BigDecimal.valueOf(from * 100L + random.nextInt((to - from) * 100), 2);
    }

    private String pick(List<String> values) {
      return values.get(random.nextInt(values.size()));
    }
  }

  private static String text(BigDecimal amount) {
    return amount.setScale(2, RoundingMode.HALF_EVEN).toPlainString();
  }

  private static String keyOf(String source) {
    return switch (source) {
      case "customers" -> "profile_id";
      case "devices" -> "device_event_id";
      default -> "transaction_id";
    };
  }

  private static void send(List<Event> events, String source, Map<String, Object> record) {
    events.add(
        new Event(source, (String) record.get("customer_id"), JSON.writeValueAsBytes(record)));
  }
}
