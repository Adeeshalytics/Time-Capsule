package lk.timecapsule.bank;

import org.springframework.boot.context.properties.ConfigurationProperties;

@ConfigurationProperties("bank")
public record BankSettings(
    long seed,
    int customers,
    String s3Endpoint,
    String s3AccessKey,
    String s3SecretKey,
    String dropBucket) {}
