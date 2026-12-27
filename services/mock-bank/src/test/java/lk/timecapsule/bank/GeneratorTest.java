package lk.timecapsule.bank;

import static org.assertj.core.api.Assertions.assertThat;

import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.HashSet;
import java.util.List;
import java.util.stream.Collectors;
import org.junit.jupiter.api.Test;

class GeneratorTest {

  private static final Instant AS_OF = Instant.parse("2026-12-01T10:10:00Z");
  private final Bank bank = new Generator(1042, 200).generate(AS_OF);

  @Test
  void theSameInputsGiveTheSameBytes() {
    Bank again = new Generator(1042, 200).generate(AS_OF);
    assertThat(bodies(again.before())).isEqualTo(bodies(bank.before()));
    assertThat(bodies(again.after())).isEqualTo(bodies(bank.after()));
    assertThat(again.answers()).isEqualTo(bank.answers());
  }

  @Test
  void everyPlantHasItsCases() {
    var counts =
        bank.answers().changes().stream()
            .collect(Collectors.groupingBy(Bank.Change::plant, Collectors.counting()));
    for (Plant plant : Plant.values()) {
      if (plant != Plant.NOTHING) {
        assertThat(counts).containsEntry(plant, (long) Plant.CASES_EACH);
      }
    }
    assertThat(bank.alerts()).hasSize(Plant.values().length * Plant.CASES_EACH);
    assertThat(bank.after()).hasSameSizeAs(bank.answers().changes());
  }

  @Test
  void onlyPlannedRepeatsAppearTwice() {
    List<String> before = bodies(bank.before());
    assertThat(before.size() - new HashSet<>(before).size()).isEqualTo(bank.answers().repeats());
    assertThat(bank.before())
        .hasSize(
            bank.answers().goodBefore() + bank.answers().repeats() + bank.answers().bad().size());
  }

  private static List<String> bodies(List<Event> events) {
    return events.stream().map(e -> new String(e.body(), StandardCharsets.UTF_8)).toList();
  }
}
