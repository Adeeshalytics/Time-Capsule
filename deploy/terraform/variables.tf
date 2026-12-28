variable "region" {
  description = "AWS region for the demo server"
  type        = string
}

variable "instance_type" {
  description = "At least 8 GB of memory"
  type        = string
  default     = "t3.large"
}

variable "k3s_version" {
  description = "Kubernetes version to install"
  type        = string
  default     = "v1.37.4+k3s1"
}

variable "chart_version" {
  description = "Released chart version to install"
  type        = string
  default     = "0.1.1"
}
