output "open" {
  description = "Makes the demo available at http://localhost:8000/review/"
  value = join(" ", [
    "aws ssm start-session --region ${var.region} --target ${aws_instance.demo.id}",
    "--document-name AWS-StartPortForwardingSession",
    "--parameters portNumber=80,localPortNumber=8000",
  ])
}
