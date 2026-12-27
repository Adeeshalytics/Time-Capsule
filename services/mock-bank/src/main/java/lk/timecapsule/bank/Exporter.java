package lk.timecapsule.bank;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import lk.timecapsule.bank.Bank.Phase;
import tools.jackson.databind.SerializationFeature;
import tools.jackson.databind.json.JsonMapper;

final class Exporter {

  private static final JsonMapper JSON =
      JsonMapper.builder().enable(SerializationFeature.INDENT_OUTPUT).build();

  private Exporter() {}

  static void write(Bank bank, Path directory) throws IOException {
    for (Phase phase : Phase.values()) {
      Path folder = Files.createDirectories(directory.resolve(phase.name().toLowerCase()));
      for (var file : files(bank.events(phase)).entrySet()) {
        Files.write(folder.resolve(file.getKey() + ".jsonl"), file.getValue());
      }
    }
    var answers = Map.of("asOf", bank.asOf(), "alerts", bank.alerts(), "answers", bank.answers());
    Files.writeString(
        directory.resolve("answers.json"),
        JSON.writeValueAsString(new TreeMap<>(answers)).replace("\r\n", "\n") + "\n");
  }

  static Map<String, byte[]> files(List<Event> events) {
    Map<String, ByteArrayOutputStream> files = new TreeMap<>();
    for (Event event : events) {
      var file = files.computeIfAbsent(event.source(), name -> new ByteArrayOutputStream());
      file.writeBytes(event.body());
      file.write('\n');
    }
    Map<String, byte[]> done = new TreeMap<>();
    files.forEach((name, content) -> done.put(name, content.toByteArray()));
    return done;
  }
}
