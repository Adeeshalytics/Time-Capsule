package lk.timecapsule.bank;

import java.time.Instant;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import lk.timecapsule.bank.Bank.AnswerKey;
import lk.timecapsule.bank.Bank.Phase;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

/** Every call names its moment, so the bank keeps no state and always gives the same data. */
@RestController
class BankController {

  private final Generator generator;
  private final Publisher publisher;

  BankController(BankSettings settings, Publisher publisher) {
    this.generator = new Generator(settings.seed(), settings.customers());
    this.publisher = publisher;
  }

  @GetMapping("/alerts")
  List<Alert> alerts(@RequestParam Instant asOf) {
    return generator.generate(asOf).alerts();
  }

  @GetMapping("/answers")
  AnswerKey answers(@RequestParam Instant asOf) {
    return generator.generate(asOf).answers();
  }

  @PostMapping("/events/{phase}")
  Map<String, Integer> publish(@PathVariable String phase, @RequestParam Instant asOf) {
    return Map.of("events", publisher.toKafka(events(phase, asOf)));
  }

  @PostMapping("/files/{phase}")
  Map<String, Integer> drop(@PathVariable String phase, @RequestParam Instant asOf) {
    String name = asOf.getEpochSecond() + "-" + phase.toLowerCase(Locale.ROOT);
    return Map.of("files", publisher.toFiles(events(phase, asOf), name));
  }

  private List<Event> events(String phase, Instant asOf) {
    return generator.generate(asOf).events(Phase.valueOf(phase.toUpperCase(Locale.ROOT)));
  }
}
