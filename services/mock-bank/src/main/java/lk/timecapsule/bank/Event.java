package lk.timecapsule.bank;

/** One message as the bank sends it. The body may be invalid on purpose. */
public record Event(String source, String customerId, byte[] body) {

  public String topic() {
    return "bank." + source;
  }
}
