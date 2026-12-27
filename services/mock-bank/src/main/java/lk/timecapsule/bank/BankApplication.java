package lk.timecapsule.bank;

import java.io.IOException;
import java.nio.file.Path;
import java.time.Instant;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.boot.context.properties.ConfigurationPropertiesScan;

@SpringBootApplication
@ConfigurationPropertiesScan
public class BankApplication {

  /** Serves the API, or with {@code export <directory> <as-of>} writes one data set and exits. */
  public static void main(String[] args) throws IOException {
    if (args.length == 3 && args[0].equals("export")) {
      var bank = new Generator(1042, 200).generate(Instant.parse(args[2]));
      Exporter.write(bank, Path.of(args[1]));
      return;
    }
    SpringApplication.run(BankApplication.class, args);
  }
}
