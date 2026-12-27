package lk.timecapsule.bank;

import java.net.URI;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import org.springframework.kafka.core.KafkaTemplate;
import org.springframework.stereotype.Component;
import software.amazon.awssdk.auth.credentials.AwsBasicCredentials;
import software.amazon.awssdk.auth.credentials.StaticCredentialsProvider;
import software.amazon.awssdk.core.sync.RequestBody;
import software.amazon.awssdk.regions.Region;
import software.amazon.awssdk.services.s3.S3Client;
import software.amazon.awssdk.services.s3.model.BucketAlreadyOwnedByYouException;

@Component
class Publisher {

  private final KafkaTemplate<String, byte[]> kafka;
  private final BankSettings settings;

  Publisher(KafkaTemplate<String, byte[]> kafka, BankSettings settings) {
    this.kafka = kafka;
    this.settings = settings;
  }

  /** Sends every event and returns once Kafka has stored them all. */
  int toKafka(List<Event> events) {
    var sent =
        events.stream()
            .map(event -> kafka.send(event.topic(), event.customerId(), event.body()))
            .toArray(CompletableFuture[]::new);
    kafka.flush();
    CompletableFuture.allOf(sent).join();
    return sent.length;
  }

  int toFiles(List<Event> events, String name) {
    var files = Exporter.files(events);
    try (S3Client s3 = client()) {
      try {
        s3.createBucket(request -> request.bucket(settings.dropBucket()));
      } catch (BucketAlreadyOwnedByYouException ready) {
        // Created by an earlier drop.
      }
      files.forEach(
          (source, content) ->
              s3.putObject(
                  request ->
                      request.bucket(settings.dropBucket()).key(source + "/" + name + ".jsonl"),
                  RequestBody.fromBytes(content)));
    }
    return files.size();
  }

  private S3Client client() {
    var credentials = AwsBasicCredentials.create(settings.s3AccessKey(), settings.s3SecretKey());
    return S3Client.builder()
        .endpointOverride(URI.create(settings.s3Endpoint()))
        .region(Region.US_EAST_1)
        .credentialsProvider(StaticCredentialsProvider.create(credentials))
        .forcePathStyle(true)
        .build();
  }
}
