variable "region" {
  type    = string
  default = "us-east-2" # the only region the Free plan allows
}

variable "name" {
  type    = string
  default = "shoplite"
}

variable "kubernetes_version" {
  type    = string
  default = null # EKS's current default
}

variable "node_instance_type" {
  type    = string
  default = "m7i-flex.large"
}

variable "node_count" {
  type    = number
  default = 2
}

variable "db_instance_class" {
  type    = string
  default = "db.t4g.micro"
}

variable "db_engine_version" {
  type    = string
  default = "18.3"
}

variable "db_master_password" {
  type      = string
  sensitive = true
}
